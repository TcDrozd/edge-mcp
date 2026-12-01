"""Home Assistant read tools: ha_states and ha_history.

Uses the HA REST API with a long-lived token for a dedicated non-admin user.
Only entities listed in tools.yaml can be asked about.
"""

# No `from __future__ import annotations` here: argument types are built at
# runtime from the allowlist, so they must be real objects, not strings.

from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import quote

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from ..lan import LanError
from ..registry import ToolSpec
from . import ToolContext, add_tool, choice

MAX_HISTORY_POINTS = 200
KEPT_ATTRIBUTES = ("friendly_name", "unit_of_measurement", "device_class")


def _slim_state(raw: dict) -> dict:
    attrs = raw.get("attributes") or {}
    out = {
        "entity_id": raw.get("entity_id"),
        "state": raw.get("state"),
        "last_changed": raw.get("last_changed"),
    }
    out.update({k: attrs[k] for k in KEPT_ATTRIBUTES if k in attrs})
    return out


def register_states(mcp: FastMCP, spec: ToolSpec, ctx: ToolContext) -> None:
    entities: list[str] = spec.opt("entities")
    groups: dict[str, list[str]] = spec.opt("groups") or {}
    names = list(groups) + entities

    async def ha_states(name: choice(names) | None = None) -> list[dict]:  # type: ignore[valid-type]
        if name is None:
            wanted = entities
        elif name in groups:
            wanted = groups[name]
        else:
            wanted = [name]
        try:
            token = ctx.lan.credential(spec.credential_env)
        except LanError as exc:
            raise ToolError(str(exc)) from exc
        out = []
        for entity_id in wanted:
            try:
                raw = await ctx.lan.get_json(f"{spec.target}/api/states/{quote(entity_id, safe='._')}", token=token)
            except LanError as exc:
                out.append({"entity_id": entity_id, "error": str(exc)})
                continue
            out.append(_slim_state(raw))
        return out

    add_tool(
        mcp,
        spec,
        ctx,
        ha_states,
        "Current state of allowlisted Home Assistant entities. 'name' is one entity or a named group; "
        "leave it empty for every allowlisted entity.",
    )


def register_history(mcp: FastMCP, spec: ToolSpec, ctx: ToolContext) -> None:
    entities: list[str] = spec.opt("entities")
    max_hours: int = spec.opt("max_hours")

    async def ha_history(
        entity_id: choice(entities),  # type: ignore[valid-type]
        hours: Annotated[int, Field(ge=1, le=max_hours)] = min(6, max_hours),
    ) -> dict:
        end = datetime.now(UTC)
        start = end - timedelta(hours=hours)
        try:
            raw = await ctx.lan.get_json(
                f"{spec.target}/api/history/period/{start.isoformat()}",
                token=ctx.lan.credential(spec.credential_env),
                params={
                    "filter_entity_id": entity_id,
                    "end_time": end.isoformat(),
                    "minimal_response": "",
                    "no_attributes": "",
                },
            )
        except LanError as exc:
            raise ToolError(str(exc)) from exc
        points = raw[0] if raw and isinstance(raw, list) and isinstance(raw[0], list) else []
        slim = [{"state": p.get("state"), "at": p.get("last_changed")} for p in points]
        return {
            "entity_id": entity_id,
            "hours": hours,
            "truncated": len(slim) > MAX_HISTORY_POINTS,
            "points": slim[-MAX_HISTORY_POINTS:],
        }

    add_tool(
        mcp,
        spec,
        ctx,
        ha_history,
        f"State changes of one allowlisted Home Assistant entity over the last few hours (up to {max_hours}).",
    )
