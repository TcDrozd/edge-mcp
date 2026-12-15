"""Tests for agent_chat.clean() / older_cursor() against the export endpoint's response shape."""

import pytest
from fastmcp.exceptions import ToolError

from edge_mcp.tools.agent_chat import clean, older_cursor

CHAT = "ampersand_main"


def resp(*messages, **extra):
    return {"chat": CHAT, "messages": list(messages), **extra}


USER = {"role": "user", "id": "a", "time": "2026-12-14T18:23:43+00:00", "sender": "Dana", "text": "check the build"}
CALL = {"role": "tool_call", "id": "b", "time": "t", "tool": "exec", "call_id": "c1", "text": '{"command": "make"}'}
RESULT = {"role": "tool_result", "id": "c", "time": "t", "tool": "exec", "call_id": "c1", "is_error": False, "text": "ok"}
REPLY = {"role": "assistant", "id": "d", "time": "t", "model": "gpt-6.1-terra", "text": "Build is green."}


def test_text_only_by_default():
    rows = clean(resp(USER, CALL, RESULT, REPLY), chat=CHAT, limit=10, max_chars=100)
    assert [r["role"] for r in rows] == ["user", "assistant"]
    assert rows[0]["sender"] == "Dana" and rows[1]["model"] == "gpt-6.1-terra"


def test_tools_when_asked():
    rows = clean(resp(USER, CALL, RESULT, REPLY), chat=CHAT, limit=10, max_chars=100, include_tools=True)
    assert [r["role"] for r in rows] == ["user", "tool_call", "tool_result", "assistant"]
    assert rows[1] == {"role": "tool_call", "time": "t", "text": '{"command": "make"}', "tool": "exec", "call_id": "c1"}
    assert "is_error" not in rows[2]
    failed = dict(RESULT, is_error=True)
    assert clean(resp(failed), chat=CHAT, limit=1, max_chars=100, include_tools=True)[0]["is_error"] is True


def test_caps_and_drops():
    long = dict(REPLY, text="x" * 500)
    junk = [{"role": "system", "text": "s"}, {"role": "user", "text": "   "}, {"role": "user"}, "nope",
            dict(CALL, tool="t" * 200, call_id="c" * 200)]
    rows = clean(resp(long, *junk), chat=CHAT, limit=10, max_chars=100, include_tools=True)
    assert rows[0]["text"] == "x" * 100 and rows[0]["truncated"] is True
    assert len(rows) == 2 and len(rows[1]["tool"]) == 64 and len(rows[1]["call_id"]) == 80
    # tool rows are dropped when not asked for, even if the endpoint sent them
    assert clean(resp(CALL, RESULT), chat=CHAT, limit=10, max_chars=100) == []


def test_limit_keeps_whole_stored_message():
    text = dict(REPLY, id="m", text="running make")
    call = dict(CALL, id="m")
    rows = clean(resp(USER, text, call), chat=CHAT, limit=1, max_chars=100, include_tools=True)
    assert [r["role"] for r in rows] == ["assistant", "tool_call"]
    rows = clean(resp(USER, REPLY, dict(REPLY, id="e")), chat=CHAT, limit=1, max_chars=100)
    assert len(rows) == 1


@pytest.mark.parametrize("bad", [None, [], {"chat": "other", "messages": []}, {"chat": CHAT, "messages": {}}])
def test_rejects_bad_shape(bad):
    with pytest.raises(ToolError):
        clean(bad, chat=CHAT, limit=5, max_chars=100)


@pytest.mark.parametrize("value,expected", [
    ("123", "123"), ("1" * 15, "1" * 15), ("0", None), ("12a", None), ("123\n", None),
    (123, None), ("1" * 16, None), (None, None),
])
def test_older_cursor(value, expected):
    assert older_cursor(resp(older=value)) == expected
