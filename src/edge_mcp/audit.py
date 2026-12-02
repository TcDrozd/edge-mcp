"""SQLite audit log of every tool call: who, what, how big, how long, outcome.

Never stores tokens or LAN credentials. Arguments are stored because every
tool argument is a name from an allowlist, never free text or a secret.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

from fastmcp.exceptions import AuthorizationError, ToolError
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware, MiddlewareContext

SCHEMA = """
CREATE TABLE IF NOT EXISTS tool_calls (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT    NOT NULL,
    subject      TEXT,
    tool         TEXT    NOT NULL,
    arguments    TEXT,
    result_bytes INTEGER,
    latency_ms   INTEGER NOT NULL,
    outcome      TEXT    NOT NULL CHECK (outcome IN ('allowed', 'denied', 'error')),
    error        TEXT
);
CREATE INDEX IF NOT EXISTS tool_calls_ts ON tool_calls (ts);
"""

MAX_ARGS_CHARS = 1000


class AuditLog:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def write(self, **row) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO tool_calls (ts, subject, tool, arguments, result_bytes, latency_ms, outcome, error)"
                " VALUES (:ts, :subject, :tool, :arguments, :result_bytes, :latency_ms, :outcome, :error)",
                row,
            )

    def recent(self, limit: int = 50) -> list[dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM tool_calls ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def _result_size(result) -> int:
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        return len(json.dumps(structured, default=str))
    total = 0
    for block in getattr(result, "content", None) or []:
        total += len(getattr(block, "text", "") or "")
    return total


class AuditMiddleware(Middleware):
    def __init__(self, log: AuditLog):
        self.log = log

    async def on_call_tool(self, context: MiddlewareContext, call_next):
        started = time.monotonic()
        params = context.message
        token = get_access_token()
        args = json.dumps(getattr(params, "arguments", None) or {}, default=str)[:MAX_ARGS_CHARS]
        row = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "subject": token.claims.get("sub") if token and token.claims else None,
            "tool": getattr(params, "name", "?"),
            "arguments": args,
            "result_bytes": None,
            "outcome": "allowed",
            "error": None,
        }
        try:
            result = await call_next(context)
            row["result_bytes"] = _result_size(result)
            return result
        except AuthorizationError as exc:
            row["outcome"], row["error"] = "denied", str(exc)[:200]
            raise
        except ToolError as exc:
            row["outcome"], row["error"] = "error", str(exc)[:200]
            raise
        except Exception as exc:
            row["outcome"], row["error"] = "error", type(exc).__name__
            raise
        finally:
            row["latency_ms"] = int((time.monotonic() - started) * 1000)
            try:
                await asyncio.to_thread(self.log.write, **row)
            except Exception:  # auditing must never take the server down
                pass
