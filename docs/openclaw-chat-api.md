# OpenClaw transcript export API, v1

`agent_chat_history` reads transcripts through the Ampersand export helper
on the OpenClaw host. The Flask service and the exporter run separately
from edge-mcp. The helper serves files written by the exporter. Neither the
HTTP client nor the helper needs an OpenClaw Gateway credential.

## Request

```http
GET /v1/chats/ampersand_ops/messages?limit=20&max_chars=2000&include_tools=true&cursor=123
Authorization: Bearer {token}
Accept: application/json
```

The path is `/v1/chats/{chat}/messages`. The model chooses a short name from
`tools.yaml` matching `^[a-z][a-z0-9_]{0,31}$`. An operator can check the
helper's `GET /v1/chats` to populate the list. edge-mcp never discovers or
enables new chats automatically.

| Query parameter | What edge-mcp sends |
| --- | --- |
| `limit` | Requested row count from 1 through `max_messages` (up to 50). Defaults to the smaller of 20 and `max_messages`. |
| `max_chars` | Configured character cap per row, 200–4000. Always sent, including on text-only requests. |
| `include_tools` | `true` only when the caller requests tool calls and results. Omitted by default. |
| `cursor` | Previous page's `older` string, 1–15 decimal digits with no leading zero. Omitted for the latest page. |

## Example response with tool output

```json
{
  "chat": "ampersand_ops",
  "messages": [
    {"role": "user", "id": "a", "time": "2026-12-14T15:04:05+00:00", "sender": "Dana", "text": "Check the build"},
    {"role": "assistant", "id": "b", "time": null, "model": "example", "text": "Checking now."},
    {"role": "tool_call", "id": "b", "time": null, "tool": "build_status", "call_id": "c1", "text": "{}"},
    {"role": "tool_result", "id": "c", "time": null, "tool": "build_status", "call_id": "c1", "text": "Passed"}
  ],
  "older": "100"
}
```

The helper returns the requested chat and a `messages` array, oldest first.
An empty array is valid. To read further back, send `cursor=100` with the
same chat and tool visibility as in this example. The last page omits `older`.
edge-mcp drops malformed cursors from responses.

Rows from one stored message share a contiguous `id` group. The helper
keeps that group together at a page boundary. When trimming to the newest
`limit` rows, edge-mcp retains any earlier rows with that same boundary
`id` and removes the internal IDs from its result. A tool call and its
result may belong to different messages. Use `call_id` to match them.

## Filtering and errors

- edge-mcp rejects a mismatched chat or a missing or non-list `messages` value.
- It keeps `user` and `assistant` text, adding `tool_call` and `tool_result`
  only when requested. It discards blank or non-string text, other roles and
  unknown fields. All returned content is untrusted.
- It trims text to `max_chars` and sets `truncated: true` if either side
  shortened it. Each row includes `time` (up to 40 characters or `null`).
  Spoken rows may include `sender` (80 characters) and assistant rows may
  include `model` (64 characters).
- Tool rows may include `tool` (64 characters) and `call_id` (80 characters).
  Only failed results carry `is_error: true`.
- Use a tailnet-only listener and a dedicated bearer token. edge-mcp follows
  no redirects, caps the response at 1,000,000 bytes and reports non-200
  status codes without exposing the body. It audits request arguments
  and result size without recording returned text or tool output.
- Keep the helper's allowlist independent of the client. Export only the
  intended group chats. Exclude DMs, private sessions and cron sessions.
  Compare tokens in constant time and keep credentials and transcript text
  out of helper logs and error bodies.
