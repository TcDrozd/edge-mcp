"""More than one WorkOS user may sign in; each keeps its own identity."""

import sqlite3

import pytest

from edge_mcp.auth import OwnerOnlyJWTVerifier, build_auth
from edge_mcp.config import ConfigError, Settings

from conftest import CLAUDE, OWNER

BASE_ENV = {"EDGE_MCP_BASE_URL": "https://x", "EDGE_MCP_AUTHKIT_DOMAIN": "https://y"}


def subs(value):
    return Settings.from_env({**BASE_ENV, "EDGE_MCP_OWNER_SUB": value}).allowed_subs


def test_single_id_still_works():
    assert subs("user_a") == ("user_a",)


def test_comma_list_is_stripped_deduped_and_keeps_order():
    assert subs(" user_b , user_a,,user_b, ") == ("user_b", "user_a")


@pytest.mark.parametrize("value", [",", " , ,", "   "])
def test_empty_list_fails(value):
    with pytest.raises(ConfigError, match="at least one"):
        subs(value)


@pytest.mark.parametrize("value", ["user_a,agent_reg_x", "client_123", "user_a, User_b"])
def test_non_user_ids_fail(value):
    with pytest.raises(ConfigError, match="user_"):
        subs(value)


def test_error_does_not_echo_the_ids():
    with pytest.raises(ConfigError) as err:
        subs("user_secret,agent_reg_secret")
    assert "secret" not in str(err.value)


def test_verifier_refuses_an_empty_allowlist():
    with pytest.raises(ValueError):
        OwnerOnlyJWTVerifier(allowed_subs=[], public_key="unused", issuer="https://y", audience="https://x/mcp")


def test_build_auth_passes_every_allowed_user(settings):
    verifier = build_auth(settings).token_verifier
    assert verifier.allowed_subs == {CLAUDE, OWNER}


@pytest.mark.parametrize("sub", [CLAUDE, OWNER])
async def test_each_listed_user_gets_in(make_app, all_tools_file, session, token, sub):
    app = make_app(all_tools_file)
    async with session(app, token(sub=sub)) as s:
        assert (await s.start()).status_code == 200


@pytest.mark.parametrize(
    "kwargs",
    [
        {"sub": "user_not_listed"},
        {"sub": "agent_reg_01ABC"},
        {"sub": CLAUDE, "sub_profile": "ai_agent"},
        {"sub": ""},
    ],
)
async def test_others_are_refused(make_app, all_tools_file, session, token, kwargs):
    app = make_app(all_tools_file)
    async with session(app, token(**kwargs)) as s:
        assert (await s.start()).status_code == 401


async def test_audit_tells_the_users_apart(make_app, all_tools_file, session, token, settings):
    app = make_app(all_tools_file)
    for sub in (CLAUDE, OWNER):
        async with session(app, token(sub=sub)) as s:
            await s.start()
            await s.call("tools/call", {"name": "ping", "arguments": {}})
    rows = sqlite3.connect(settings.audit_db).execute("SELECT subject, tool, outcome FROM tool_calls ORDER BY id").fetchall()
    assert rows == [(CLAUDE, "ping", "allowed"), (OWNER, "ping", "allowed")]
