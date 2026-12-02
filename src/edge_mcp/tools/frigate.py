"""frigate_events: recent detections by camera and label.

Frigate's internal API (port 5000) has no auth; if you use the authenticated
port instead, put a token in the env var named by credential_env.
"""

# No `from __future__ import annotations` here (see ha.py).

from datetime import UTC, datetime
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from ..lan import LanError
from ..registry import ToolSpec
from . import ToolContext, add_tool, choice


def _iso(ts) -> str | None:
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(float(ts), UTC).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return None


def register(mcp: FastMCP, spec: ToolSpec, ctx: ToolContext) -> None:
    cameras: list[str] = spec.opt("cameras")
    labels: list[str] = spec.opt("labels")
    max_events: int = spec.opt("max_events")

    async def frigate_events(
        camera: choice(cameras) | None = None,  # type: ignore[valid-type]
        label: choice(labels) | None = None,  # type: ignore[valid-type]
        limit: Annotated[int, Field(ge=1, le=max_events)] = min(10, max_events),
    ) -> list[dict]:
        params = {
            "cameras": camera or ",".join(cameras),
            "labels": label or ",".join(labels),
            "limit": limit,
        }
        try:
            raw = await ctx.lan.get_json(
                f"{spec.target}/api/events",
                token=ctx.lan.credential(spec.credential_env),
                params=params,
            )
        except LanError as exc:
            raise ToolError(str(exc)) from exc
        out = []
        for ev in raw if isinstance(raw, list) else []:
            # Belt and braces: drop anything outside the allowlist even if Frigate returns it.
            if ev.get("camera") not in cameras or ev.get("label") not in labels:
                continue
            data = ev.get("data") or {}
            out.append(
                {
                    "camera": ev.get("camera"),
                    "label": ev.get("label"),
                    "start": _iso(ev.get("start_time")),
                    "end": _iso(ev.get("end_time")),
                    "score": data.get("top_score", ev.get("top_score")),
                    "zones": ev.get("zones") or [],
                }
            )
        return out

    add_tool(
        mcp,
        spec,
        ctx,
        frigate_events,
        "Recent Frigate detections, newest first, for allowlisted cameras and labels. No images or video.",
    )
