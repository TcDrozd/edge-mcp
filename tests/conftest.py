import json
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastmcp.server.auth.providers.jwt import RSAKeyPair
from fastmcp.server.auth.providers.workos import AuthKitProvider

from edge_mcp.auth import OwnerOnlyJWTVerifier
from edge_mcp.config import Settings
from edge_mcp.lan import LanClient
from edge_mcp.registry import load_tools
from edge_mcp.server import build_server

ROOT = Path(__file__).resolve().parent.parent
ISSUER = "https://example.authkit.app"
BASE = "https://mcp.example.com"
OWNER = "user_owner"
CLAUDE = "user_claude"  # the dedicated user the claude.ai connector signs in as


@pytest.fixture
def keypair():
    return RSAKeyPair.generate()


@pytest.fixture(autouse=True)
def lan_credentials(monkeypatch):
    monkeypatch.setenv("HA_TOKEN", "test-ha-token")


@pytest.fixture
def settings(tmp_path):
    return Settings.from_env(
        {
            "EDGE_MCP_BASE_URL": BASE,
            "EDGE_MCP_AUTHKIT_DOMAIN": ISSUER,
            "EDGE_MCP_OWNER_SUB": f"{CLAUDE}, {OWNER}",
            "EDGE_MCP_TOOLS_FILE": str(tmp_path / "tools.yaml"),
            "EDGE_MCP_AUDIT_DB": str(tmp_path / "audit.db"),
        }
    )


@pytest.fixture
def all_tools_file(settings):
    text = (ROOT / "tools.example.yaml").read_text().replace("enabled: false", "enabled: true")
    settings.tools_file.write_text(text)
    return settings.tools_file


def fake_lan_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.startswith("/api/states/"):
        entity = path.rsplit("/", 1)[1]
        return httpx.Response(
            200,
            json={
                "entity_id": entity,
                "state": "on",
                "last_changed": "2026-12-01T12:00:00+00:00",
                "attributes": {"friendly_name": "Living room", "secret_attr": "should not leak"},
            },
        )
    if path.startswith("/api/history/period/"):
        return httpx.Response(200, json=[[{"state": "open", "last_changed": "t1"}, {"state": "closed", "last_changed": "t2"}]])
    if path == "/api/events":
        return httpx.Response(
            200,
            json=[
                {"camera": "front", "label": "person", "start_time": 1764590400, "end_time": None, "data": {"top_score": 0.9}},
                {"camera": "not_allowed", "label": "person", "start_time": 1764590400},
            ],
        )
    if path == "/status":
        return httpx.Response(200, json={"ok": True, "watcher": request.url.host})
    return httpx.Response(404)


@pytest.fixture
def make_app(settings, keypair):
    def _make(tools_file, ws_connect=None):
        verifier = OwnerOnlyJWTVerifier(
            allowed_subs=settings.allowed_subs,
            public_key=keypair.public_key,
            issuer=ISSUER,
            audience=settings.resource_url,
            algorithm="RS256",
        )
        auth = AuthKitProvider(authkit_domain=ISSUER, base_url=BASE, token_verifier=verifier)
        lan = LanClient(transport=httpx.MockTransport(fake_lan_handler))
        mcp = build_server(settings, load_tools(tools_file), auth=auth, lan=lan, ws_connect=ws_connect)
        return mcp.http_app(path="/mcp")

    return _make


@pytest.fixture
def token(keypair, settings):
    def _token(sub=OWNER, **claims):
        return keypair.create_token(
            subject=sub,
            issuer=ISSUER,
            audience=settings.resource_url,
            additional_claims=claims or None,
        )

    return _token


class McpSession:
    """Just enough of a streamable-HTTP MCP client for tests."""

    def __init__(self, client: httpx.AsyncClient, bearer: str | None):
        self.client = client
        self.headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if bearer:
            self.headers["Authorization"] = f"Bearer {bearer}"
        self._id = 0

    async def send(self, method, params=None, notify=False):
        body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            self._id += 1
            body["id"] = self._id
        resp = await self.client.post("/mcp", headers=self.headers, json=body)
        if "mcp-session-id" in resp.headers:
            self.headers["mcp-session-id"] = resp.headers["mcp-session-id"]
        return resp

    @staticmethod
    def parse(resp):
        if resp.headers.get("content-type", "").startswith("text/event-stream"):
            for line in resp.text.splitlines():
                if line.startswith("data:"):
                    return json.loads(line[5:])
        return resp.json()

    async def start(self):
        resp = await self.send(
            "initialize",
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
        )
        if resp.status_code == 200:
            await self.send("notifications/initialized", notify=True)
        return resp

    async def call(self, method, params=None):
        return self.parse(await self.send(method, params))


@pytest.fixture
def session():
    @asynccontextmanager
    async def _session(app, bearer=None):
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
                yield McpSession(client, bearer)

    return _session
