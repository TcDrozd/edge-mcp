"""homelab_status: one summary across your status endpoints ("watchers").

Each watcher is any URL that returns JSON; this passes each one through,
capped in size, without assuming its fields.
"""


import asyncio
import json

from fastmcp import FastMCP

from ..lan import LanError
from ..registry import ToolSpec
from . import ToolContext, add_tool, choice

MAX_WATCHER_CHARS = 4000


def register(mcp: FastMCP, spec: ToolSpec, ctx: ToolContext) -> None:
    watchers: dict[str, str] = spec.opt("watchers")

    async def fetch(name: str, url: str) -> tuple[str, dict]:
        try:
            data = await ctx.lan.get_json(url, token=ctx.lan.credential(spec.credential_env))
        except LanError as exc:
            return name, {"ok": False, "error": str(exc)}
        text = json.dumps(data, default=str)
        if len(text) > MAX_WATCHER_CHARS:
            return name, {"ok": True, "truncated": True, "data": text[:MAX_WATCHER_CHARS]}
        return name, {"ok": True, "data": data}

    async def homelab_status(watcher: choice(list(watchers)) | None = None) -> dict:  # type: ignore[valid-type]
        targets = {watcher: watchers[watcher]} if watcher else watchers
        results = await asyncio.gather(*(fetch(n, u) for n, u in targets.items()))
        return dict(results)

    add_tool(
        mcp,
        spec,
        ctx,
        homelab_status,
        "Status of the allowlisted homelab status endpoints. "
        "Leave 'watcher' empty for all of them.",
    )
