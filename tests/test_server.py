import sqlite3

import pytest

from edge_mcp.config import ConfigError, Settings


async def test_no_token_gets_401_with_resource_metadata(make_app, all_tools_file, session):
    app = make_app(all_tools_file)
    async with session(app) as s:
        resp = await s.start()
    assert resp.status_code == 401
    assert 'resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource/mcp"' in resp.headers[
        "www-authenticate"
    ]


async def test_resource_metadata_matches_connector_url(make_app, all_tools_file, session):
    app = make_app(all_tools_file)
    async with session(app) as s:
        resp = await s.client.get("/.well-known/oauth-protected-resource/mcp")
    assert resp.json()["resource"] == "https://mcp.example.com/mcp"
    assert resp.json()["authorization_servers"] == ["https://example.authkit.app/"] or resp.json()[
        "authorization_servers"
    ] == ["https://example.authkit.app"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"sub": "user_someone_else"},
        {"sub_profile": "ai_agent"},
    ],
)
async def test_non_owner_tokens_are_rejected(make_app, all_tools_file, session, token, kwargs):
    app = make_app(all_tools_file)
    async with session(app, token(**kwargs)) as s:
        resp = await s.start()
    assert resp.status_code == 401


async def test_wrong_audience_is_rejected(make_app, all_tools_file, session, keypair):
    bad = keypair.create_token(subject="user_owner", issuer="https://example.authkit.app", audience="https://other/mcp")
    app = make_app(all_tools_file)
    async with session(app, bad) as s:
        resp = await s.start()
    assert resp.status_code == 401


async def test_owner_sees_only_enabled_tools(make_app, tmp_path, session, token):
    tools_file = tmp_path / "only_ping.yaml"
    tools_file.write_text("tools:\n  ping:\n    enabled: true\n")
    app = make_app(tools_file)
    async with session(app, token()) as s:
        assert (await s.start()).status_code == 200
        listed = await s.call("tools/list")
    assert [t["name"] for t in listed["result"]["tools"]] == ["ping"]


async def test_tools_offer_allowlists_as_enums_and_are_read_only(make_app, all_tools_file, session, token):
    app = make_app(all_tools_file)
    async with session(app, token()) as s:
        await s.start()
        tools = {t["name"]: t for t in (await s.call("tools/list"))["result"]["tools"]}
    assert set(tools) == {"ping", "homelab_status", "ha_states", "ha_history", "frigate_events", "agent_chat_history"}
    for t in tools.values():
        assert t["annotations"]["readOnlyHint"] is True
    schema = str(tools["ha_states"]["inputSchema"])
    assert "light.living_room" in schema and "living_room" in schema
    assert "front" in str(tools["frigate_events"]["inputSchema"])


async def test_ha_states_returns_slim_fields(make_app, all_tools_file, session, token):
    app = make_app(all_tools_file)
    async with session(app, token()) as s:
        await s.start()
        out = await s.call("tools/call", {"name": "ha_states", "arguments": {"name": "living_room"}})
    rows = out["result"]["structuredContent"]["result"]
    assert [r["entity_id"] for r in rows] == ["light.living_room", "switch.living_room_fan"]
    assert "secret_attr" not in str(rows)


async def test_entity_outside_allowlist_is_refused(make_app, all_tools_file, session, token):
    app = make_app(all_tools_file)
    async with session(app, token()) as s:
        await s.start()
        out = await s.call("tools/call", {"name": "ha_states", "arguments": {"name": "lock.front_door"}})
    assert out.get("error") or out["result"].get("isError")


async def test_frigate_drops_events_outside_allowlist(make_app, all_tools_file, session, token):
    app = make_app(all_tools_file)
    async with session(app, token()) as s:
        await s.start()
        out = await s.call("tools/call", {"name": "frigate_events", "arguments": {}})
    events = out["result"]["structuredContent"]["result"]
    assert [e["camera"] for e in events] == ["front"]


async def test_history_and_homelab_status(make_app, all_tools_file, session, token):
    app = make_app(all_tools_file)
    async with session(app, token()) as s:
        await s.start()
        hist = await s.call("tools/call", {"name": "ha_history", "arguments": {"entity_id": "binary_sensor.front_door", "hours": 2}})
        status = await s.call("tools/call", {"name": "homelab_status", "arguments": {"watcher": "system"}})
        too_long = await s.call(
            "tools/call", {"name": "ha_history", "arguments": {"entity_id": "binary_sensor.front_door", "hours": 500}}
        )
    assert [p["state"] for p in hist["result"]["structuredContent"]["points"]] == ["open", "closed"]
    assert list(status["result"]["structuredContent"]) == ["system"]
    assert too_long.get("error") or too_long["result"].get("isError")


async def test_calls_are_audited_without_tokens(make_app, all_tools_file, session, token, settings):
    bearer = token()
    app = make_app(all_tools_file)
    async with session(app, bearer) as s:
        await s.start()
        await s.call("tools/call", {"name": "ping", "arguments": {}})
    rows = sqlite3.connect(settings.audit_db).execute("SELECT subject, tool, outcome FROM tool_calls").fetchall()
    assert rows == [("user_owner", "ping", "allowed")]
    assert bearer not in settings.audit_db.read_bytes().decode(errors="ignore")


def test_settings_require_owner_and_https():
    with pytest.raises(ConfigError, match="EDGE_MCP_OWNER_SUB"):
        Settings.from_env({"EDGE_MCP_BASE_URL": "https://x", "EDGE_MCP_AUTHKIT_DOMAIN": "https://y"})
    with pytest.raises(ConfigError, match="https"):
        Settings.from_env(
            {"EDGE_MCP_BASE_URL": "http://x", "EDGE_MCP_AUTHKIT_DOMAIN": "https://y", "EDGE_MCP_OWNER_SUB": "user_u"}
        )
