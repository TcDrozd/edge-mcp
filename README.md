# edge-mcp

A small, read-only MCP server for a homelab. It runs on a public cloud VM (the
"edge"), sits behind nginx, and reaches the home LAN over Tailscale, so nothing
at home is exposed to the internet.
claude.ai adds it as a custom connector; sign-in is WorkOS AuthKit, so no key
is ever pasted anywhere.

```
claude.ai ──HTTPS──> nginx (edge VM) ──> edge-mcp :8000 ──Tailscale──> HA / Frigate / watchers
                         │
                         └─ sign-in happens on AuthKit's page, not here
```

## What's in this skeleton

- **Sign-in:** `AuthKitProvider` as the OAuth resource server. Tokens must be
  signed by your AuthKit domain, carry `aud` = the exact connector URL, have
  `sub` = your WorkOS user ID, and not be an `ai_agent` token. Anything else is a 401.
- **Tools from `tools.yaml` only.** A tool not listed, or not `enabled`, never
  registers. Unknown names, write scopes and non-http targets fail at startup.
- **Allowlists as enums.** Every argument is a name from `tools.yaml`
  (entities, groups, cameras, labels, watchers). No tool takes a URL, host,
  path, command or free text.
- **Tools:** `ping` (on), plus `homelab_status`, `ha_states`, `ha_history` and
  `frigate_events` (written and tested against fakes, off in the example config).
- **LAN calls:** GET only, short timeout, no redirects, 1 MB response cap,
  small structured results instead of raw payloads.
- **Audit:** SQLite `tool_calls` table: time, subject, tool, arguments, result
  size, latency, allowed/denied/error. Never tokens or LAN credentials.
- **Container:** non-root, read-only root filesystem, all capabilities dropped,
  bound to `127.0.0.1:8000`, audit DB on a bind mount, secrets from `.env`.
- **nginx sketch:** `deploy/nginx-edge-mcp.conf` with `limit_req`, streaming
  settings, and the Anthropic range lock ready to uncomment.

## Run it locally

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest -q

cp tools.example.yaml tools.yaml       # only ping is enabled
export EDGE_MCP_BASE_URL=http://localhost:8000
export EDGE_MCP_AUTHKIT_DOMAIN=https://your-app.authkit.app
export EDGE_MCP_OWNER_SUB=user_XXXXXXXX
export EDGE_MCP_TOOLS_FILE=./tools.yaml EDGE_MCP_AUDIT_DB=./data/audit.db
edge-mcp
```

In another shell, an unauthenticated call should get the discovery reply:

```bash
curl -si -X POST http://localhost:8000/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' | head -5
# HTTP/1.1 401 Unauthorized
# www-authenticate: Bearer resource_metadata="http://localhost:8000/.well-known/oauth-protected-resource/mcp"
```

## Deploy on the edge VM

```bash
cp .env.example .env && chmod 600 .env    # fill in base URL, AuthKit domain, your user ID
cp tools.example.yaml tools.yaml
mkdir -p data && sudo chown 10001 data    # the container's non-root user writes audit.db here
docker compose up -d --build
```

Then add `deploy/nginx-edge-mcp.conf` to the MCP hostname's server block,
test discovery and sign-in with MCP Inspector, and only then uncomment the
`allow 160.79.104.0/21; deny all;` lines. After that, test from home over Tailscale.

## WorkOS setup

1. Staging environment, Connect > Configuration: turn on Client ID Metadata
   Document, and Dynamic Client Registration as a fallback.
2. Add `EDGE_MCP_BASE_URL` + `/mcp` (exactly) as the default Resource Indicator.
   The server checks `aud` against that same string.
3. Create your one user, turn off open sign-up, and put the user ID in
   `EDGE_MCP_OWNER_SUB`.

## Scopes

`tools.yaml` gives every tool a scope (`homelab.read`), but enforcement is off
by default (`EDGE_MCP_ENFORCE_SCOPES=false`) until you confirm that AuthKit
actually puts that scope in your tokens. Until then the owner check is the gate.

## Looking at the audit log

```bash
sqlite3 data/audit.db "SELECT ts, tool, outcome, latency_ms, arguments FROM tool_calls ORDER BY id DESC LIMIT 20;"
```

## Not here on purpose

No shell, exec, generic HTTP or Proxmox tool, ever. `ha_control` (writes) is a
later, separate decision and would need the `homelab.write` scope, which v1
refuses to load.
