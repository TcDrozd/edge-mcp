# OpenClaw chat helper API, v1

The contract between edge-mcp's `agent_chat_history` tool and the OpenClaw chat
helper, a small service that runs on the OpenClaw host. The helper owns
everything sensitive: the Gateway connection and credentials, and the mapping
from chat names to OpenClaw session keys. edge-mcp only knows the helper's URL,
a bearer token and the chat names.

This document lives in both repositories. Change it in both, or bump the
version.

## Request

```
GET /v1/chats/{chat}/messages?limit={n}
Authorization: Bearer {token}
Accept: application/json
```

- `chat`: a chat name from the helper's config, matching `^[a-z][a-z0-9_]{0,31}$`.
  The helper maps it to a group session key. Session keys never appear in the
  API.
- `limit`: integer from 1 to 50. Optional, default 20.
- No other query parameters, methods or paths are served.

## Response: 200

```json
{
  "chat": "team_ops",
  "messages": [
    {"role": "user", "time": "2026-12-14T15:04:05+00:00", "sender": "Dana", "text": "can you check the build?"},
    {"role": "assistant", "time": "2026-12-14T15:04:30+00:00", "text": "Build is green.", "truncated": true}
  ]
}
```

- `chat`: the name from the request path, echoed back.
- `messages`: oldest first, at most `limit` items. Empty list if the chat has
  no messages.
- Each message:
  - `role`: `"user"` or `"assistant"`. Nothing else.
  - `text`: non-empty string, plain text only. The helper drops tool calls, tool
    results, system rows and non-text content, then caps each message at its
    configured `max_chars`.
  - `time`: ISO 8601 with a UTC offset, or `null` when OpenClaw gave none.
  - `sender`: optional display name, at most 80 characters.
  - `truncated`: optional, only ever `true`. Present when the helper or OpenClaw
    shortened the text.

edge-mcp ignores fields it doesn't know, so the helper may add fields without a
version bump. Removing or changing a field needs `/v2/`.

## Errors

Any status other than 200, with a short body such as
`{"error": "gateway unavailable"}`. edge-mcp never shows the body to the model.
Error bodies must not carry message text, session keys, paths or tokens.

| Status | When |
|--------|------|
| 400 | `limit` not an integer from 1 to 50, or an unexpected query parameter |
| 401 | missing or wrong bearer token |
| 404 | unknown chat name or unknown path |
| 405 | any method other than GET |
| 502 | the helper couldn't read from OpenClaw |
| 504 | OpenClaw didn't answer in time |

## Rules for the helper

- Listen on the host's tailnet address, never on all interfaces.
- Compare the bearer token in constant time.
- Never redirect. edge-mcp doesn't follow redirects.
- Keep responses under 1 MB, edge-mcp's response cap.
- Only group session keys (`agent:<agent>:<channel>:group:<id>[:topic:<n>]`)
  may be configured. Refuse DMs, the main session and cron sessions at startup.
- Don't log message text.

## What edge-mcp does with it

- Asks only for chat names listed in its own `tools.yaml`, so each side checks
  its own allowlist.
- Refuses the response if `chat` doesn't match or `messages` isn't a list.
- Re-checks every message: drops rows with another role or no text, re-caps
  text at its own `max_chars`, cuts `sender` to 80 characters and `time` to 40.
- Records the chat name and limit in its audit log, never message text.
