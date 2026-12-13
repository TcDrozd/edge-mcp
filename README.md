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
  signed by your AuthKit domain, carry `aud` = the exact connector URL, have a
  `sub` listed in `EDGE_MCP_OWNER_SUB`, and not be an `ai_agent` token.
  Anything else is a 401. List a dedicated user for the claude.ai connector
  plus your own: the audit log keeps them apart, and you can cut either off alone.
- **Tools from `tools.yaml` only.** A tool not listed, or not `enabled`, never
  registers. Unknown names, write scopes and non-http targets fail at startup.
- **Allowlists as enums.** Every argument is a name from `tools.yaml`
  (entities, groups, cameras, labels, watchers). No tool takes a URL, host,
  path, command or free text.
- **Tools:** `ping` (on), plus `homelab_status`, `ha_states`, `ha_history`,
  `frigate_events` and `agent_chat_history` (written and tested against fakes,
  off in the example config).
- **LAN calls:** GET only, short timeout, no redirects, 1 MB response cap,
  small structured results instead of raw payloads.
- **Audit:** SQLite `tool_calls` table: time, subject, tool, arguments, result
  size, latency, allowed/denied/error. Never tokens or LAN credentials.
- **Container:** non-root, read-only root filesystem, all capabilities dropped,
  bound to `127.0.0.1` only (port 8000, or `EDGE_MCP_HOST_PORT`), audit DB on a
  bind mount, secrets from `.env`. No startup banner, and FastMCP's PyPI update
  check is off, so the server makes no outbound calls of its own.
- **nginx sketch:** `deploy/nginx-edge-mcp.conf` with `limit_req`, streaming
  settings, and the lock to Anthropic's published ranges ready to uncomment.

## Run it locally

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest -q

cp tools.example.yaml tools.yaml       # only ping is enabled
export EDGE_MCP_BASE_URL=http://localhost:8000
export EDGE_MCP_AUTHKIT_DOMAIN=https://your-app.authkit.app
export EDGE_MCP_OWNER_SUB=user_XXXXXXXX            # comma-separate to allow more than one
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
cp .env.example .env && chmod 600 .env    # fill in base URL, AuthKit domain, allowed user IDs
cp tools.example.yaml tools.yaml
mkdir -p data && sudo chown 10001 data    # the container's non-root user writes audit.db here
docker compose up -d --build
```

If something else already uses port 8000, set `EDGE_MCP_HOST_PORT` in `.env`
rather than editing `docker-compose.yml`, so `git pull` stays clean.

Then add `deploy/nginx-edge-mcp.conf` to the MCP hostname's server block,
test discovery and sign-in with MCP Inspector, and only then uncomment the
`allow …; deny all;` lines: Anthropic's two published outbound ranges
([list](https://platform.claude.com/docs/en/api/ip-addresses)), plus your tailnet
if you want to keep testing from home. After that, reach `/mcp` from home over
Tailscale (point the hostname at the VM's tailnet address).
If the hostname is shared with another app, add only the `/mcp` and
`/.well-known/oauth-*` locations, not the catch-all `location /`.

### Small VM? Build on your own machine

On a free-tier-sized VM (about 1 GB of RAM, a fraction of a CPU), the image
build can stall the whole box for many minutes. Build where you work instead,
and ship the finished image over SSH:

```bash
deploy/push-image.sh <ssh-host> [remote-dir]    # remote-dir defaults to edge-mcp
```

It builds the commit you have checked out for the VM's CPU (it asks the VM, so
an arm64 laptop can build for an x86_64 VM), labels the image with that commit,
streams it with `docker save | ssh … docker load`, and restarts the container
with `docker compose up -d --no-build`. Config changes (`docker-compose.yml`,
`.env`, `tools.yaml`) still reach the VM through `git pull` and your own edits.
`<ssh-host>` is any SSH alias, so it can point at a private address (a VPN or
tailnet) if the public path is slow or unreliable for large uploads.

To see which commit the VM runs:

```bash
docker image inspect edge-mcp:local --format '{{index .Config.Labels "org.opencontainers.image.revision"}}'
```

The first start after a restart can take a minute on a throttled VM.

### Use an image from GitHub Actions

Pull requests to `main` and pushes to `main` run pytest on Python 3.12 and 3.14.
If both pass, native amd64 and arm64 runners build the image and start Compose
with the example configuration. The smoke test checks the container user,
audit database, pairing CLI, health endpoint, OAuth discovery and the 401
challenge for an unsigned MCP request. CI needs no homelab credentials.

On a push to `main`, each successful container job uploads the exact image it
tested and a SHA-256 checksum as a workflow artifact for seven days. Deployment
is manual. No runner connects to the VM.

From a successful **CI and delivery** run on `main`, download the artifact for
the desired commit and the VM's CPU (`uname -m` on the VM gives `x86_64` for
`amd64` or `aarch64` for `arm64`). Extract it into an empty directory.
From that directory on your machine, with the VM configured as above:

```bash
host=my-edge-vm    # your SSH alias
shasum -a 256 -c edge-mcp-*.tar.gz.sha256 &&
  ssh "$host" 'docker load && cd edge-mcp && docker compose up -d --no-build --wait' < edge-mcp-*.tar.gz
```

Adjust the remote directory if necessary. Keep the VM's Compose file in sync
with the selected revision. The archive contains the `edge-mcp:local` image
only. The VM keeps its own configuration, device identity and audit data.
To roll back the image, repeat with a previous successful artifact.

## OpenClaw group chat (`agent_chat_history`)

Lets Claude read what an OpenClaw agent and the people in one of its group
chats (say, a Telegram group) have been saying, so it can check in on the
agent. It can't post, run tools or touch config.

How it stays narrow:

- edge-mcp is its **own paired device** on the Gateway, approved for
  `operator.read` only. It calls exactly one RPC, `chat.history`, and drops the
  device connection unless it receives exactly `operator.read`.
  The chat allowlist is enforced by edge-mcp. The Gateway scope itself covers
  other reads, so protect the device file like a credential.
- The model picks a chat by short name (`team_chat`); the session key, URL and
  token never reach it. Only **group** session keys load
  (`agent:<agent>:<channel>:group:<id>[:topic:<n>]`): no DMs, no main session.
- Tool calls, tool results and system rows are dropped; each message is capped
  at `max_chars`. The audit log stores the chat name and limit, never text.
- The device key and token live in `identity_file` (chmod 600, never in git).
  The Gateway's shared token is typed once at a hidden prompt to pair, then
  forgotten. Revoke anytime on the OpenClaw host with `openclaw devices revoke`
  or `openclaw devices remove`.

Use a direct `wss://` endpoint on your tailnet, for example through Tailscale
Serve. The client rejects redirects. For initial pairing, avoid a direct
loopback connection or a plain SSH port forward. OpenClaw [does not issue a
new device token to this backend client on direct loopback](https://docs.openclaw.ai/gateway/protocol/handshake).

1. On the OpenClaw host, find the group's session key:
   `openclaw sessions --json` (look for `...:group:<chatId>`).
2. Add the `agent_chat_history` entry to `tools.yaml` with that key under
   `chats`, leave `enabled: false` for now.
3. Make the identity folder and pair (the container user is uid 10001):
   ```bash
   sudo install -d -m 700 -o 10001 openclaw
   docker compose run --rm -it -v "$PWD/openclaw:/config/openclaw" edge-mcp edge-mcp-openclaw-pair init
   docker compose run --rm -it -v "$PWD/openclaw:/config/openclaw" edge-mcp edge-mcp-openclaw-pair pair
   ```
   `pair` prints a request id. On the OpenClaw host, `openclaw devices list`
   should show it asking for role `operator`, scope `operator.read`; then
   `openclaw devices approve <requestId>` and run `pair` again. It checks the
   new device token in memory before saving it. Look for
   `granted scopes: operator.read` and `readable` for each chat. An empty
   result does not confirm the session key. Verify it against a known group
   message before relying on the tool.
4. Mount the folder read-only in `docker-compose.yml`
   (`- ./openclaw:/config/openclaw:ro`), set `enabled: true`, recreate.

## WorkOS setup

1. Staging environment, Connect > Configuration: turn on Client ID Metadata
   Document, and Dynamic Client Registration as a fallback.
2. Add `EDGE_MCP_BASE_URL` + `/mcp` (exactly) as the default Resource Indicator.
   The server checks `aud` against that same string.
3. Create the users that may sign in (normal AuthKit users, not agent
   registrations): one dedicated to the claude.ai connector, and your own.
   Turn off open sign-up, and put both user IDs in `EDGE_MCP_OWNER_SUB`,
   comma-separated.

## Cutting off a user

An MCP sign-in through AuthKit is an application authorization, not an AuthKit
login session. So the dashboard shows no sessions for these users, and ending
sessions does **not** stop a connector: its refresh token keeps working, and
by default it has no expiry. Two ways that do work:

- **Here, immediately:** remove the user ID from `EDGE_MCP_OWNER_SUB` and
  recreate the container (`docker compose up -d --force-recreate --no-build`).
  Every request is checked against the list, so the next call is a 401, and
  signing in again doesn't help.
- **At WorkOS:** delete that user's authorization for the client
  (`DELETE /user_management/users/{user_id}/authorized_applications/{client_id}`,
  with your WorkOS API key). That removes its refresh tokens; an access token
  already issued still works until it expires (5 minutes by default).

## Scopes

`tools.yaml` gives every tool a scope (`homelab.read`), but enforcement is off
by default (`EDGE_MCP_ENFORCE_SCOPES=false`) until you confirm that AuthKit
actually puts that scope in your tokens. Until then the owner check is the gate.

## Looking at the audit log

```bash
sqlite3 data/audit.db "SELECT ts, tool, outcome, latency_ms, arguments FROM tool_calls ORDER BY id DESC LIMIT 20;"
```

## Not here on purpose

No shell, exec, generic HTTP or Proxmox tool, ever. No tool that posts into an
agent's chat; reading the group is as far as `agent_chat_history` goes. `ha_control` (writes) is a
later, separate decision and would need the `homelab.write` scope, which v1
refuses to load.
