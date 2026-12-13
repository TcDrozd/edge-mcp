"""App wiring: settings + sign-in + allowlisted tools + audit, served on /mcp."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import asynccontextmanager

from fastmcp import FastMCP
from fastmcp.server.auth import AuthProvider
from starlette.requests import Request
from starlette.responses import JSONResponse

from .audit import AuditLog, AuditMiddleware
from .auth import build_auth
from .config import Settings
from .lan import LanClient
from .registry import ToolSpec, load_tools
from .tools import ToolContext, agent_chat, frigate, ha, homelab, ping

log = logging.getLogger("edge_mcp")

BUILDERS: dict[str, Callable] = {
    "ping": ping.register,
    "homelab_status": homelab.register,
    "ha_states": ha.register_states,
    "ha_history": ha.register_history,
    "frigate_events": frigate.register,
    "agent_chat_history": agent_chat.register,
}

MCP_PATH = "/mcp"


def build_server(
    settings: Settings,
    specs: list[ToolSpec],
    *,
    auth: AuthProvider | None = None,
    lan: LanClient | None = None,
    ws_connect: Callable | None = None,
) -> FastMCP:
    lan = lan or LanClient(timeout=settings.lan_timeout)

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            await lan.aclose()

    mcp = FastMCP(
        "edge-mcp",
        instructions="Read-only view of a homelab: Home Assistant, Frigate, status endpoints and, if enabled, an agent group chat.",
        auth=auth if auth is not None else build_auth(settings),
        middleware=[AuditMiddleware(AuditLog(settings.audit_db))],
        lifespan=lifespan,
    )

    ctx = ToolContext(lan=lan, enforce_scopes=settings.enforce_scopes, gateway_timeout=settings.gateway_timeout)
    if ws_connect is not None:
        ctx.ws_connect = ws_connect
    enabled = [s for s in specs if s.enabled]
    for spec in enabled:
        BUILDERS[spec.name](mcp, spec, ctx)
    log.info("Registered tools: %s", ", ".join(s.name for s in enabled) or "(none)")

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_request: Request) -> JSONResponse:
        # Liveness only, for the container healthcheck. nginx does not expose it.
        return JSONResponse({"ok": True})

    return mcp


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = Settings.from_env()
    specs = load_tools(settings.tools_file)
    mcp = build_server(settings, specs)
    # No banner: it also triggers FastMCP's PyPI update check on every start, an
    # outbound call this server has no use for (the Dockerfile sets
    # FASTMCP_CHECK_FOR_UPDATES=off as well).
    mcp.run(transport="http", host=settings.host, port=settings.port, path=MCP_PATH, show_banner=False)


if __name__ == "__main__":
    main()
