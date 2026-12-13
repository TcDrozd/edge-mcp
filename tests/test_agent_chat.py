"""agent_chat_history and the read-only OpenClaw gateway client, against a fake gateway."""

import asyncio
import base64
import hashlib
import json
import os
import sqlite3
import stat

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from websockets.asyncio.server import serve

from edge_mcp import openclaw_gateway, openclaw_pair
from edge_mcp.openclaw_gateway import (
    DeviceIdentity,
    GatewayError,
    PairingRequired,
    open_session,
)
from edge_mcp.registry import RegistryError, load_tools
from edge_mcp.tools.agent_chat import normalize

SESSION_KEY = "agent:main:telegram:group:-1009876543210"
DEVICE_TOKEN = "device-token-read-only"
SHARED = "shared-gateway-secret"
SECRET_TEXT = "the quiet password is pelican"  # stands in for chat content that must not reach logs


def _unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class FakeGateway:
    """Speaks just enough of the OpenClaw gateway protocol, and checks what the client sends."""

    def __init__(self, *, scopes=("operator.read",), pairing=False, issue_token=None, history=None, refuse=None):
        self.scopes = list(scopes)
        self.pairing = pairing
        self.issue_token = issue_token
        self.history = history if history is not None else {"messages": []}
        self.refuse = refuse
        self.calls = []
        self.connects = []

    async def connect(self, url, **kwargs):
        assert kwargs["max_size"] <= 2_000_000
        self.url = url
        return FakeSocket(self)


class FakeSocket:
    def __init__(self, gw):
        self.gw = gw
        self.nonce = "nonce-123"
        self.ts = 1765500000000
        self.out = [{"type": "event", "event": "connect.challenge", "payload": {"nonce": self.nonce, "ts": self.ts}}]
        self.closed = False

    async def recv(self):
        assert self.out, "client waited for a frame the fake never sends"
        return json.dumps(self.out.pop(0))

    async def send(self, raw):
        frame = json.loads(raw)
        if frame["method"] == "connect":
            self._connect(frame)
        else:
            self.gw.calls.append((frame["method"], frame["params"]))
            self.out.append({"type": "event", "event": "tick", "payload": {}})  # noise the client must skip
            if self.gw.refuse:
                self.out.append({"type": "res", "id": frame["id"], "ok": False, "error": {"code": "FORBIDDEN"}})
            else:
                self.out.append({"type": "res", "id": frame["id"], "ok": True, "payload": self.gw.history})

    def _connect(self, frame):
        p = frame["params"]
        dev = p["device"]
        raw_pub = _unb64(dev["publicKey"])
        assert dev["id"] == hashlib.sha256(raw_pub).hexdigest()
        assert dev["nonce"] == self.nonce and dev["signedAt"] == self.ts
        assert p["role"] == "operator" and p["scopes"] == ["operator.read"]
        assert p["client"]["id"] == "gateway-client" and p["minProtocol"] == 4
        token = (p.get("auth") or {}).get("token")
        # Independently encode the v3 payload, so a client serialization change
        # cannot silently change both sides of the signature test.
        assert p["maxProtocol"] == 4
        assert p["client"]["mode"] == "backend"
        assert (p["client"]["platform"], p["client"]["deviceFamily"]) == ("linux", "server")
        payload = (
            f"v3|{dev['id']}|gateway-client|backend|operator|operator.read|"
            f"{self.ts}|{token}|{self.nonce}|linux|server"
        )
        Ed25519PublicKey.from_public_bytes(raw_pub).verify(_unb64(dev["signature"]), payload.encode())  # raises if bad
        self.gw.connects.append(token)
        if self.gw.pairing:
            err = {"code": "NOT_PAIRED", "details": {"code": "PAIRING_REQUIRED", "requestId": "req-42"}}
            self.out.append({"type": "res", "id": frame["id"], "ok": False, "error": err})
            return
        if token not in {DEVICE_TOKEN, SHARED}:
            self.out.append({"type": "res", "id": frame["id"], "ok": False, "error": {"details": {"code": "AUTH_TOKEN_MISMATCH"}}})
            return
        auth = {"role": "operator", "scopes": self.gw.scopes}
        if self.gw.issue_token:
            auth["deviceToken"] = self.gw.issue_token
        self.out.append({"type": "res", "id": frame["id"], "ok": True, "payload": {"type": "hello-ok", "protocol": 4, "auth": auth}})

    async def close(self):
        self.closed = True


HISTORY = {
    "messages": [
        {"role": "user", "content": [{"type": "text", "text": "Dana: can you check the build?"}], "timestamp": 1765490000000, "senderName": "Dana"},
        {"role": "assistant", "content": [{"type": "toolCall", "name": "exec"}], "timestamp": 1765490001000},
        {"role": "toolResult", "content": [{"type": "text", "text": "raw tool output"}], "timestamp": 1765490002000},
        {"role": "assistant", "content": "x" * 5000, "timestamp": 1765490003000},
        {"role": "assistant", "content": SECRET_TEXT, "timestamp": 1765490004000},
    ]
}


def tools_yaml(tmp_path, identity, **extra):
    lines = [
        "tools:",
        "  agent_chat_history:",
        "    enabled: true",
        "    target: wss://gateway.example.ts.net",
        f"    identity_file: {identity}",
        "    max_messages: 10",
        "    max_chars: 300",
        "    chats:",
        f"      team_chat: {SESSION_KEY}",
    ]
    lines += [f"    {k}: {v}" for k, v in extra.items()]
    p = tmp_path / "chat_tools.yaml"
    p.write_text("\n".join(lines) + "\n")
    return p


@pytest.fixture
def identity(tmp_path):
    path = tmp_path / "openclaw" / "device.json"
    DeviceIdentity.generate().with_token(DEVICE_TOKEN).save(path)
    return path


# --- registry --------------------------------------------------------------


def test_registry_accepts_group_session(tmp_path, identity):
    (spec,) = load_tools(tools_yaml(tmp_path, identity))
    assert spec.target == "wss://gateway.example.ts.net"
    assert spec.opt("chats") == {"team_chat": SESSION_KEY}


@pytest.mark.parametrize(
    "key",
    [
        "agent:main:main",  # the agent's main session
        "agent:main:telegram:direct:12345",  # a DM
        "agent:main:cron:nightly",
        "agent:main:telegram:group:-100;rm",
    ],
)
def test_registry_refuses_non_group_sessions(tmp_path, identity, key):
    p = tools_yaml(tmp_path, identity)
    p.write_text(p.read_text().replace(SESSION_KEY, key))
    with pytest.raises(RegistryError, match="group session key"):
        load_tools(p)


@pytest.mark.parametrize(
    ("old", "new", "match"),
    [
        ("wss://gateway.example.ts.net", "https://gateway.example.ts.net", "ws://"),
        ("wss://gateway.example.ts.net", "wss://user:pw@gateway.example.ts.net", "credentials"),
        ("max_messages: 10", "max_messages: 500", "max_messages"),
        ("max_chars: 300", "max_chars: 10", "max_chars"),
    ],
)
def test_registry_bounds(tmp_path, identity, old, new, match):
    p = tools_yaml(tmp_path, identity)
    p.write_text(p.read_text().replace(old, new))
    with pytest.raises(RegistryError, match=match):
        load_tools(p)


def test_registry_refuses_relative_identity_and_credential_env(tmp_path, identity):
    with pytest.raises(RegistryError, match="absolute"):
        load_tools(tools_yaml(tmp_path, "device.json"))
    with pytest.raises(RegistryError, match="credential_env"):
        load_tools(tools_yaml(tmp_path, identity, credential_env="GATEWAY_TOKEN"))


# --- identity --------------------------------------------------------------


def test_identity_file_is_private_and_round_trips(identity):
    assert stat.S_IMODE(os.stat(identity).st_mode) == 0o600
    loaded = DeviceIdentity.load(identity)
    assert loaded.token == DEVICE_TOKEN and len(loaded.device_id) == 64


def test_tampered_identity_is_refused(identity):
    data = json.loads(identity.read_text())
    data["device_id"] = "0" * 64
    identity.write_text(json.dumps(data))
    with pytest.raises(GatewayError, match="doesn't match"):
        DeviceIdentity.load(identity)


# --- gateway client --------------------------------------------------------


async def test_history_over_loopback_websocket(identity, monkeypatch):
    # Exercise the actual websockets client and its connection options. No
    # Tailscale, Gateway installation or real identity is needed.
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    gw = FakeGateway(history=HISTORY)

    async def handler(socket):
        peer = FakeSocket(gw)
        await socket.send(await peer.recv())  # challenge
        async for request in socket:
            await peer.send(request)
            while peer.out:
                await socket.send(await peer.recv())

    params = {"sessionKey": SESSION_KEY, "limit": 6, "maxBytes": 262144}
    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with open_session(f"ws://127.0.0.1:{port}", DeviceIdentity.load(identity), timeout=3) as conn:
            assert await conn.call("chat.history", params, timeout=3) == HISTORY
    assert gw.connects == [DEVICE_TOKEN]
    assert gw.calls == [("chat.history", params)]


async def test_session_refuses_broader_grant(identity):
    gw = FakeGateway(scopes=["operator.read", "operator.write"])
    with pytest.raises(GatewayError, match="expected only operator.read"):
        async with open_session("wss://gw", DeviceIdentity.load(identity), connect=gw.connect):
            pass


async def test_only_chat_history_can_be_called(identity):
    gw = FakeGateway()
    async with open_session("wss://gw", DeviceIdentity.load(identity), connect=gw.connect) as s:
        with pytest.raises(GatewayError, match="not allowed"):
            await s.call("chat.send", {"sessionKey": SESSION_KEY, "message": "hi"}, timeout=1)
    assert gw.calls == []


async def test_unpaired_identity_never_connects(tmp_path):
    path = tmp_path / "device.json"
    DeviceIdentity.generate().save(path)
    gw = FakeGateway()
    with pytest.raises(GatewayError, match="isn't paired"):
        async with open_session("wss://gw", DeviceIdentity.load(path), connect=gw.connect):
            pass
    assert gw.connects == []


async def test_pairing_required_reports_request(identity):
    gw = FakeGateway(pairing=True)
    with pytest.raises(PairingRequired) as exc:
        async with open_session("wss://gw", DeviceIdentity.load(identity), connect=gw.connect):
            pass
    assert exc.value.request_id == "req-42"


# --- normalizing ------------------------------------------------------------


def test_normalize_keeps_only_spoken_text():
    rows = normalize(HISTORY, limit=10, max_chars=300)
    assert [r["role"] for r in rows] == ["user", "assistant", "assistant"]
    assert rows[0]["sender"] == "Dana" and rows[0]["time"] == "2025-12-11T21:53:20+00:00"
    assert rows[1]["truncated"] is True and len(rows[1]["text"]) == 300
    assert "raw tool output" not in json.dumps(rows)
    assert normalize(HISTORY, limit=1, max_chars=300)[0]["text"] == SECRET_TEXT


def test_normalize_tolerates_junk():
    assert normalize(None, limit=5, max_chars=300) == []
    assert normalize({"messages": [None, 3, {"role": "user"}]}, limit=5, max_chars=300) == []


# --- end to end through MCP -------------------------------------------------


async def test_tool_lists_chat_names_not_session_keys(make_app, tmp_path, identity, session, token):
    app = make_app(tools_yaml(tmp_path, identity), ws_connect=FakeGateway().connect)
    async with session(app, token()) as s:
        await s.start()
        (tool,) = (await s.call("tools/list"))["result"]["tools"]
    assert tool["name"] == "agent_chat_history"
    assert tool["annotations"]["readOnlyHint"] is True
    schema = json.dumps(tool["inputSchema"])
    assert "team_chat" in schema and SESSION_KEY not in schema and "gateway.example" not in schema


async def test_tool_reads_history_and_audit_keeps_no_text(make_app, tmp_path, identity, session, token, settings):
    gw = FakeGateway(history=HISTORY)
    app = make_app(tools_yaml(tmp_path, identity), ws_connect=gw.connect)
    async with session(app, token()) as s:
        await s.start()
        out = await s.call("tools/call", {"name": "agent_chat_history", "arguments": {"chat": "team_chat", "limit": 2}})
    result = out["result"]["structuredContent"]
    assert result["chat"] == "team_chat"
    assert [m["text"] for m in result["messages"]][-1] == SECRET_TEXT
    assert len(result["messages"]) == 2
    assert gw.calls == [("chat.history", {"sessionKey": SESSION_KEY, "limit": 6, "maxBytes": 262144})]
    assert gw.connects == [DEVICE_TOKEN] and gw.url == "wss://gateway.example.ts.net"
    with sqlite3.connect(settings.audit_db) as conn:
        rows = conn.execute("select tool, arguments, outcome from tool_calls").fetchall()
    assert rows == [("agent_chat_history", '{"chat": "team_chat", "limit": 2}', "allowed")]
    assert SECRET_TEXT not in settings.audit_db.read_bytes().decode("latin-1")


async def test_tool_rejects_unlisted_chat_and_reports_refusal(make_app, tmp_path, identity, session, token):
    gw = FakeGateway(refuse=True)
    app = make_app(tools_yaml(tmp_path, identity), ws_connect=gw.connect)
    async with session(app, token()) as s:
        await s.start()
        bad = await s.call("tools/call", {"name": "agent_chat_history", "arguments": {"chat": "other_group"}})
        refused = await s.call("tools/call", {"name": "agent_chat_history", "arguments": {"chat": "team_chat"}})
    assert bad.get("error") or bad["result"]["isError"] is True
    assert gw.calls == [("chat.history", {"sessionKey": SESSION_KEY, "limit": 30, "maxBytes": 262144})]
    assert refused["result"]["isError"] is True
    assert "FORBIDDEN" in refused["result"]["content"][0]["text"]


# --- pairing CLI ----------------------------------------------------------------


def test_pairing_flow(tmp_path, monkeypatch, capsys):
    ident_path = tmp_path / "openclaw" / "device.json"
    tools = tools_yaml(tmp_path, ident_path)
    assert openclaw_pair.main(["init", "--tools-file", str(tools)]) == 0
    assert stat.S_IMODE(os.stat(ident_path).st_mode) == 0o600
    assert DeviceIdentity.load(ident_path).token is None

    monkeypatch.setattr(openclaw_pair.getpass, "getpass", lambda prompt: SHARED)
    waiting = FakeGateway(pairing=True)
    monkeypatch.setattr(openclaw_gateway, "_GatewayConnect", waiting.connect)
    assert openclaw_pair.main(["pair", "--tools-file", str(tools)]) == 3
    assert "openclaw devices approve req-42" in capsys.readouterr().out
    assert waiting.connects == [SHARED]

    approved = FakeGateway(scopes=["operator.read"], issue_token=DEVICE_TOKEN, history=HISTORY)
    monkeypatch.setattr(openclaw_gateway, "_GatewayConnect", approved.connect)
    assert openclaw_pair.main(["pair", "--tools-file", str(tools)]) == 0
    out = capsys.readouterr().out
    assert "team_chat: readable" in out and SECRET_TEXT not in out
    saved = DeviceIdentity.load(ident_path)
    assert saved.token == DEVICE_TOKEN
    assert SHARED not in ident_path.read_text()
    # pair connects once with the shared secret, then check reconnects with the device token only
    assert approved.connects == [SHARED, DEVICE_TOKEN]


def test_pairing_keeps_existing_identity_when_device_grant_is_too_broad(tmp_path, identity, monkeypatch):
    tools = tools_yaml(tmp_path, identity)
    DeviceIdentity.load(identity).with_token("prior-token").save(identity)
    original = identity.read_bytes()
    pairing = FakeGateway(issue_token=DEVICE_TOKEN)
    device = FakeGateway(scopes=["operator.read", "operator.write"])

    async def connect(*args, **kwargs):
        gateway = device if pairing.connects else pairing
        return await gateway.connect(*args, **kwargs)

    monkeypatch.setattr(openclaw_pair.getpass, "getpass", lambda prompt: SHARED)
    monkeypatch.setattr(openclaw_gateway, "_GatewayConnect", connect)
    assert openclaw_pair.main(["pair", "--tools-file", str(tools)]) == 5
    assert device.connects == [DEVICE_TOKEN] and not device.calls
    assert identity.read_bytes() == original


def test_pairing_never_persists_echoed_shared_token(tmp_path, identity, monkeypatch):
    tools = tools_yaml(tmp_path, identity)
    original = identity.read_bytes()
    gw = FakeGateway(issue_token=SHARED)
    monkeypatch.setattr(openclaw_pair.getpass, "getpass", lambda prompt: SHARED)
    monkeypatch.setattr(openclaw_gateway, "_GatewayConnect", gw.connect)
    assert openclaw_pair.main(["pair", "--tools-file", str(tools)]) != 0
    assert identity.read_bytes() == original


@pytest.mark.parametrize("stage", ["send", "recv"])
async def test_rpc_timeout_covers_the_whole_exchange(stage):
    class StalledSocket:
        async def send(self, request):
            if stage == "send":
                await asyncio.sleep(0.5)
                pytest.fail("send was outside the timeout")

        async def recv(self):
            await asyncio.sleep(0.5)
            pytest.fail("recv was outside the timeout")

    gw = openclaw_gateway.GatewaySession(StalledSocket(), ["operator.read"], None)
    with pytest.raises(GatewayError, match="timed out") as caught:
        await gw.call("chat.history", {}, timeout=0.01)
    assert SECRET_TEXT not in str(caught.value)


async def test_check_reports_disconnect_without_printing_transport_details(tmp_path, identity, monkeypatch, capsys):
    tools = tools_yaml(tmp_path, identity)
    gw = FakeGateway()

    class Disconnected(FakeSocket):
        async def recv(self):
            if self.gw.calls:
                raise ConnectionResetError(SECRET_TEXT)
            return await super().recv()

    async def connect(*args, **kwargs):
        return Disconnected(gw)

    monkeypatch.setattr(openclaw_gateway, "_GatewayConnect", connect)
    assert await openclaw_pair.cmd_check(openclaw_pair._spec(tools), 1) != 0
    output = capsys.readouterr()
    assert SECRET_TEXT not in output.out + output.err


def test_stale_temp_file_cannot_change_identity_permissions(identity):
    stale = identity.with_suffix(".json.tmp")
    stale.touch()
    stale.chmod(0o644)
    DeviceIdentity.load(identity).save(identity)
    assert stat.S_IMODE(identity.stat().st_mode) == 0o600


@pytest.mark.parametrize("scopes", [[], ["operator.read", None], ["operator.read", {}]])
async def test_malformed_grant_is_not_normalized_to_read_only(identity, scopes):
    gw = FakeGateway(scopes=scopes)
    with pytest.raises(GatewayError):
        async with open_session("wss://gw", DeviceIdentity.load(identity), connect=gw.connect):
            pass
    assert not gw.calls


async def test_gateway_error_fields_are_not_forwarded_to_mcp_or_audit(
    make_app, tmp_path, identity, session, token, settings
):
    class Refusal(FakeSocket):
        async def send(self, raw):
            await super().send(raw)
            if self.gw.calls:
                self.out[-1]["error"] = {"code": "FORBIDDEN", "details": {"code": SECRET_TEXT}}

    async def connect(*args, **kwargs):
        return Refusal(FakeGateway(refuse=True))

    app = make_app(tools_yaml(tmp_path, identity), ws_connect=connect)
    async with session(app, token()) as client:
        await client.start()
        result = await client.call("tools/call", {"name": "agent_chat_history", "arguments": {"chat": "team_chat"}})
    assert result["result"]["isError"]
    assert SECRET_TEXT not in json.dumps(result)
    with sqlite3.connect(settings.audit_db) as db:
        row = db.execute("SELECT outcome, error FROM tool_calls").fetchone()
    assert row[0] == "error" and SECRET_TEXT not in row[1]


async def test_redirect_is_rejected_before_authentication(identity, monkeypatch):
    from http import HTTPStatus

    monkeypatch.setenv("no_proxy", "127.0.0.1")
    contacted = False

    async def handler(socket):
        nonlocal contacted
        contacted = True
        await socket.close()

    async def route(connection, request):
        if request.path == "/":
            response = connection.respond(HTTPStatus.FOUND, "Moved")
            response.headers["Location"] = "/other"
            return response

    async with serve(handler, "127.0.0.1", 0, process_request=route) as server:
        port = server.sockets[0].getsockname()[1]
        with pytest.raises(GatewayError, match="InvalidStatus"):
            async with open_session(f"ws://127.0.0.1:{port}", DeviceIdentity.load(identity), timeout=3):
                pass
    assert not contacted


@pytest.mark.parametrize("bad_history", [{}, {"messages": "not a list"}])
async def test_malformed_history_cannot_pass_check(tmp_path, identity, monkeypatch, bad_history):
    gw = FakeGateway(history=bad_history)
    monkeypatch.setattr(openclaw_gateway, "_GatewayConnect", gw.connect)
    assert await openclaw_pair.cmd_check(openclaw_pair._spec(tools_yaml(tmp_path, identity)), 1) == 1
