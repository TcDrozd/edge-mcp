"""agent_chat_history against a fake OpenClaw chat helper (docs/openclaw-chat-api.md)."""

import json
import sqlite3

import httpx
import pytest
from fastmcp.exceptions import ToolError

from edge_mcp.registry import RegistryError, load_tools
from edge_mcp.tools.agent_chat import clean

HELPER = "http://openclaw-host.example.ts.net:18962"
HELPER_TOKEN = "helper-token-read-only"
SECRET_TEXT = "the quiet password is pelican"  # stands in for chat content that must not reach logs

REPLY = {
    "chat": "team_ops",
    "messages": [
        {"role": "user", "time": "2026-12-14T15:04:05+00:00", "sender": "Dana", "text": "can you check the build?"},
        {"role": "tool_result", "time": None, "text": "raw tool output"},
        {"role": "assistant", "time": None, "text": "x" * 5000},
        {"role": "assistant", "time": "2026-12-14T15:05:00+00:00", "text": SECRET_TEXT, "added_later": "ignored"},
    ],
}


def tools_yaml(tmp_path, *, target=HELPER, chats="[team_general, team_ops]", credential=True, **extra):
    lines = [
        "tools:",
        "  agent_chat_history:",
        "    enabled: true",
        f"    target: {target}",
        "    max_messages: 10",
        "    max_chars: 300",
        f"    chats: {chats}",
    ]
    if credential:
        lines.append("    credential_env: OC_CHAT_HELPER_TOKEN")
    lines += [f"    {k}: {v}" for k, v in extra.items()]
    p = tmp_path / "chat_tools.yaml"
    p.write_text("\n".join(lines) + "\n")
    return p


@pytest.fixture(autouse=True)
def helper_token(monkeypatch):
    monkeypatch.setenv("OC_CHAT_HELPER_TOKEN", HELPER_TOKEN)


class FakeHelper:
    """Answers every request with one canned response and records what edge-mcp sent."""

    def __init__(self, status=200, body=None):
        self.status = status
        self.body = REPLY if body is None else body
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body)


# --- registry --------------------------------------------------------------


def test_registry_accepts_helper_entry(tmp_path):
    (spec,) = load_tools(tools_yaml(tmp_path))
    assert spec.target == HELPER
    assert spec.credential_env == "OC_CHAT_HELPER_TOKEN"
    assert spec.opt("chats") == ["team_general", "team_ops"]
    assert (spec.opt("max_messages"), spec.opt("max_chars")) == (10, 300)


@pytest.mark.parametrize(
    "extra, match",
    [
        ({"chats": "{team_chat: agent:main:telegram:group:-1000000000000}"}, "list of chat names"),
        ({"identity_file": "/config/openclaw/device.json"}, "no longer used"),
    ],
)
def test_registry_refuses_paired_device_config(tmp_path, extra, match):
    with pytest.raises(RegistryError, match=match):
        load_tools(tools_yaml(tmp_path, **extra))


@pytest.mark.parametrize(
    "chats, match",
    [
        ("[Team]", "lowercase"),
        ("[team-ops]", "lowercase"),
        ("[1team]", "lowercase"),
        (r'["team_ops\n"]', "lowercase"),
        ("['team/../ops']", "lowercase"),
        ("[team_ops, team_ops]", "duplicates"),
        ("[]", "must not be empty"),
        ("team_ops", "list of names"),
    ],
)
def test_registry_refuses_bad_chat_names(tmp_path, chats, match):
    with pytest.raises(RegistryError, match=match):
        load_tools(tools_yaml(tmp_path, chats=chats))


def test_registry_requires_helper_token_and_http_target(tmp_path):
    with pytest.raises(RegistryError, match="credential_env"):
        load_tools(tools_yaml(tmp_path, credential=False))
    with pytest.raises(RegistryError, match="http"):
        load_tools(tools_yaml(tmp_path, target="wss://gateway.example.ts.net"))


@pytest.mark.parametrize(
    "old, new, match",
    [
        ("max_messages: 10", "max_messages: 0", "max_messages"),
        ("max_messages: 10", "max_messages: 51", "max_messages"),
        ("max_messages: 10", "max_messages: true", "max_messages"),
        ("max_chars: 300", "max_chars: 100", "max_chars"),
        ("max_chars: 300", "max_chars: 5000", "max_chars"),
    ],
)
def test_registry_bounds(tmp_path, old, new, match):
    p = tools_yaml(tmp_path)
    p.write_text(p.read_text().replace(old, new))
    with pytest.raises(RegistryError, match=match):
        load_tools(p)


# --- checking the helper's response ---------------------------------------------


def test_clean_keeps_only_spoken_text():
    rows = clean(REPLY, chat="team_ops", limit=10, max_chars=300)
    assert [r["role"] for r in rows] == ["user", "assistant", "assistant"]
    assert rows[0] == {
        "role": "user",
        "time": "2026-12-14T15:04:05+00:00",
        "text": "can you check the build?",
        "sender": "Dana",
    }
    assert rows[1]["truncated"] is True and len(rows[1]["text"]) == 300 and rows[1]["time"] is None
    assert "raw tool output" not in json.dumps(rows) and "added_later" not in json.dumps(rows)
    assert clean(REPLY, chat="team_ops", limit=1, max_chars=300) == [rows[-1]]


@pytest.mark.parametrize(
    "raw",
    [None, [], {"messages": []}, {"chat": "team_general", "messages": []}, {"chat": "team_ops", "messages": {}}],
)
def test_clean_refuses_unexpected_shapes(raw):
    with pytest.raises(ToolError, match="unexpected response"):
        clean(raw, chat="team_ops", limit=5, max_chars=300)


def test_clean_drops_junk_rows_and_caps_fields():
    junk = [None, 3, {"role": "user"}, {"role": "user", "text": "   "}, {"role": "assistant", "text": 5}, {"role": "system", "text": "hi"}]
    assert clean({"chat": "c", "messages": junk}, chat="c", limit=5, max_chars=300) == []
    (row,) = clean(
        {"chat": "c", "messages": [{"role": "user", "text": "hi", "sender": "s" * 200, "time": "t" * 100, "truncated": "yes"}]},
        chat="c",
        limit=5,
        max_chars=300,
    )
    assert len(row["sender"]) == 80 and len(row["time"]) == 40 and "truncated" not in row
    (row,) = clean({"chat": "c", "messages": [{"role": "user", "text": "hi", "time": 1765, "truncated": True}]}, chat="c", limit=5, max_chars=300)
    assert row["time"] is None and row["truncated"] is True


# --- end to end through MCP -------------------------------------------------


async def test_tool_lists_chat_names_not_url_or_token(make_app, tmp_path, session, token):
    app = make_app(tools_yaml(tmp_path), lan_handler=FakeHelper())
    async with session(app, token()) as s:
        await s.start()
        (tool,) = (await s.call("tools/list"))["result"]["tools"]
    assert tool["name"] == "agent_chat_history"
    assert tool["annotations"]["readOnlyHint"] is True
    props = tool["inputSchema"]["properties"]
    assert props["include_tools"]["default"] is False
    assert "cursor" in props and "max_chars" not in props
    schema = json.dumps(tool["inputSchema"])
    assert "team_ops" in schema and "team_general" in schema
    assert "openclaw-host" not in schema and HELPER_TOKEN not in schema


async def test_tool_reads_helper_and_audit_keeps_no_text(make_app, tmp_path, session, token, settings):
    helper = FakeHelper()
    app = make_app(tools_yaml(tmp_path), lan_handler=helper)
    async with session(app, token()) as s:
        await s.start()
        out = await s.call("tools/call", {"name": "agent_chat_history", "arguments": {"chat": "team_ops", "limit": 2}})
    result = out["result"]["structuredContent"]
    assert result["chat"] == "team_ops"
    assert [m["text"] for m in result["messages"]][-1] == SECRET_TEXT
    assert len(result["messages"]) == 2
    (req,) = helper.requests
    assert req.method == "GET"
    assert str(req.url) == f"{HELPER}/v1/chats/team_ops/messages?limit=2&max_chars=300"
    assert req.headers["Authorization"] == f"Bearer {HELPER_TOKEN}"
    with sqlite3.connect(settings.audit_db) as conn:
        rows = conn.execute("select tool, arguments, outcome from tool_calls").fetchall()
    assert rows == [("agent_chat_history", '{"chat": "team_ops", "limit": 2}', "allowed")]
    assert SECRET_TEXT not in settings.audit_db.read_bytes().decode("latin-1")


async def test_page_back_with_tool_output(make_app, tmp_path, session, token, settings):
    helper = FakeHelper(body={
        "chat": "team_ops",
        "messages": [
            {"id": "b", "role": "tool_call", "tool": "build", "call_id": "c1", "text": "{}"},
            {"id": "c", "role": "tool_result", "tool": "build", "call_id": "c1", "text": SECRET_TEXT},
        ],
        "older": "123",
    })
    app = make_app(tools_yaml(tmp_path), lan_handler=helper)
    args = {"chat": "team_ops", "include_tools": True}
    async with session(app, token()) as s:
        await s.start()
        out = await s.call("tools/call", {"name": "agent_chat_history", "arguments": args})
        page = out["result"]["structuredContent"]
        assert page["older"] == "123"
        call, result = page["messages"]
        assert call["call_id"] == result["call_id"] == "c1"
        assert result["text"] == SECRET_TEXT
        helper.body = {"chat": "team_ops", "messages": [{"id": "a", "role": "user", "text": "Build?"}]}
        out = await s.call("tools/call", {
            "name": "agent_chat_history", "arguments": {**args, "cursor": page["older"]},
        })
    assert out["result"]["structuredContent"] == {
        "chat": "team_ops", "messages": [{"role": "user", "text": "Build?", "time": None}],
    }
    first, second = helper.requests
    params = {"limit": "10", "max_chars": "300", "include_tools": "true"}
    assert dict(first.url.params) == params
    assert dict(second.url.params) == {**params, "cursor": "123"}
    with sqlite3.connect(settings.audit_db) as db:
        rows = db.execute("SELECT * FROM tool_calls").fetchall()
    assert len(rows) == 2 and SECRET_TEXT not in str(rows)


@pytest.mark.parametrize("cursor", ["0", "01", "123\n", "1" * 16, "1&limit=50"])
async def test_invalid_cursor_never_reaches_helper(make_app, tmp_path, session, token, cursor):
    helper = FakeHelper()
    app = make_app(tools_yaml(tmp_path), lan_handler=helper)
    async with session(app, token()) as s:
        await s.start()
        args = {"chat": "team_ops", "cursor": cursor}
        bad = await s.call("tools/call", {"name": "agent_chat_history", "arguments": args})
    assert bad.get("error") or bad["result"]["isError"] is True
    assert helper.requests == []


async def test_unlisted_chat_never_reaches_helper(make_app, tmp_path, session, token):
    helper = FakeHelper()
    app = make_app(tools_yaml(tmp_path), lan_handler=helper)
    async with session(app, token()) as s:
        await s.start()
        bad = await s.call("tools/call", {"name": "agent_chat_history", "arguments": {"chat": "other_group"}})
    assert bad.get("error") or bad["result"]["isError"] is True
    assert helper.requests == []


async def test_helper_error_body_is_not_forwarded_to_mcp_or_audit(make_app, tmp_path, session, token, settings):
    app = make_app(tools_yaml(tmp_path), lan_handler=FakeHelper(status=502, body={"error": SECRET_TEXT}))
    async with session(app, token()) as s:
        await s.start()
        out = await s.call("tools/call", {"name": "agent_chat_history", "arguments": {"chat": "team_ops"}})
    assert out["result"]["isError"] is True
    assert "HTTP 502" in out["result"]["content"][0]["text"]
    assert SECRET_TEXT not in json.dumps(out)
    with sqlite3.connect(settings.audit_db) as db:
        outcome, error = db.execute("SELECT outcome, error FROM tool_calls").fetchone()
    assert outcome == "error" and SECRET_TEXT not in error


async def test_response_for_another_chat_is_refused(make_app, tmp_path, session, token):
    misrouted = {"chat": "team_general", "messages": REPLY["messages"]}
    app = make_app(tools_yaml(tmp_path), lan_handler=FakeHelper(body=misrouted))
    async with session(app, token()) as s:
        await s.start()
        out = await s.call("tools/call", {"name": "agent_chat_history", "arguments": {"chat": "team_ops"}})
    assert out["result"]["isError"] is True
    assert "unexpected response" in out["result"]["content"][0]["text"]
    assert SECRET_TEXT not in json.dumps(out)


async def test_missing_token_stops_before_calling_helper(make_app, tmp_path, session, token, monkeypatch):
    monkeypatch.delenv("OC_CHAT_HELPER_TOKEN")
    helper = FakeHelper()
    app = make_app(tools_yaml(tmp_path), lan_handler=helper)
    async with session(app, token()) as s:
        await s.start()
        out = await s.call("tools/call", {"name": "agent_chat_history", "arguments": {"chat": "team_ops"}})
    assert out["result"]["isError"] is True
    assert "OC_CHAT_HELPER_TOKEN is not set" in out["result"]["content"][0]["text"]
    assert helper.requests == []
