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
- **Allowlists as enums.** Resource names come from `tools.yaml` (entities,
  groups, cameras, labels, watchers, chats). Other arguments are bounded
  options such as limits and page cursors. No tool takes a URL, host, path,
  command or free text.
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

For an existing installation, keep `.env`, `tools.yaml` and `data/`. Skip
the initial setup and go straight to [GHCR](#deploy-from-ghcr).

On a **new VM only**, prepare the local configuration in the repo checkout.

```bash
cp .env.example .env && chmod 600 .env    # fill in base URL, AuthKit domain, allowed user IDs
cp tools.example.yaml tools.yaml
mkdir -p data && sudo chown 10001 data    # the container's non-root user writes audit.db here
```

If something else already uses port 8000, set `EDGE_MCP_HOST_PORT` in `.env`
rather than editing `docker-compose.yml`, so `git pull` stays clean.

Start the service using [GHCR](#deploy-from-ghcr) or a [local build](#local-build-fallback).
Then add `deploy/nginx-edge-mcp.conf` to the MCP hostname's server block,
test discovery and sign-in with MCP Inspector, and only then uncomment the
`allow …; deny all;` lines: Anthropic's two published outbound ranges
([list](https://platform.claude.com/docs/en/api/ip-addresses)), plus your tailnet
if you want to keep testing from home. After that, reach `/mcp` from home over
Tailscale (point the hostname at the VM's tailnet address).
If the hostname is shared with another app, add only the `/mcp` and
`/.well-known/oauth-*` locations, not the catch-all `location /`.

### Deploy from GHCR

1. Wait for **Publish tested images to GHCR** to succeed in the
   [CI and delivery workflow](https://github.com/TcDrozd/edge-mcp/actions/workflows/ci.yml)
   on `main`. A pull request runs tests and skips publishing. The first successful
   publish creates the [container package](https://github.com/users/TcDrozd/packages/container/package/edge-mcp).
   Actions uses its built-in `GITHUB_TOKEN`. No custom secret or VM access is required.
2. On the VM, sign in once as the Linux user that runs Compose. For a private
   package, create a [personal access token (classic)](https://github.com/settings/tokens/new?scopes=read:packages)
   with only `read:packages`. Run `docker login ghcr.io -u TcDrozd` and enter it
   at the password prompt. Keep it out of the app's `.env`. For a public
   package, skip login. See [GitHub's registry guide](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry).
3. In the VM's checkout on `main`, run `git pull --ff-only`. Add this line to
   the existing `.env`, preserving the other settings.

   ```dotenv
   EDGE_MCP_IMAGE=ghcr.io/tcdrozd/edge-mcp:main
   ```

4. Check that `docker compose config --images` prints the GHCR image above.
   Pull the image and start the service. Docker selects amd64 or arm64
   for the VM. The first health check can take a minute on a small host.

   ```bash
   docker compose pull && docker compose up -d --no-build --pull never --wait
   docker compose ps
   docker inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$(docker compose ps -q edge-mcp)"
   ```

The revision should match the commit shown in the successful Actions run.
For later releases, wait for publishing to finish and run the following in
the VM's checkout. Each deployment is manual.

```bash
git pull --ff-only &&
  docker compose pull &&
  docker compose up -d --no-build --pull never --wait
```

To roll back, set `EDGE_MCP_IMAGE` in `.env` to
`ghcr.io/tcdrozd/edge-mcp:sha-<full-commit-SHA>` from a previous successful
publish. Repeat the pull and start commands. Restore `:main` to resume
tracking new builds. If you need to undo the first switch and still have
the old local image, remove the setting and run
`docker compose up -d --no-build --pull never --wait`.

### Local build fallback

With `EDGE_MCP_IMAGE` unset, Compose uses `edge-mcp:local`. To build directly
on a host with enough memory, run `docker compose up -d --build`.

#### Build on another machine over SSH

On a free-tier-sized VM (about 1 GB of RAM, a fraction of a CPU), the image
build can stall the whole box for many minutes. Build where you work instead,
and ship the finished image over SSH:

```bash
deploy/push-image.sh <ssh-host> [remote-dir]    # remote-dir defaults to edge-mcp
```

It builds the commit you have checked out for the VM's CPU (it asks the VM, so
an arm64 laptop can build for an x86_64 VM), labels the image with that commit,
streams it with `docker save | ssh … docker load`, and restarts the container
with a one-time `EDGE_MCP_IMAGE=edge-mcp:local` override. Config changes (`docker-compose.yml`,
`.env`, `tools.yaml`) still reach the VM through `git pull` and your own edits.
`<ssh-host>` is any SSH alias, so it can point at a private address (a VPN or
tailnet) if the public path is slow or unreliable for large uploads.

To see which commit the VM runs:

```bash
docker inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$(docker compose ps -q edge-mcp)"
```

The first start after a restart can take a minute on a throttled VM.

### How CI publishes images

Pull requests to `main` and pushes to `main` run pytest on Python 3.12 and 3.14.
If both pass, native amd64 and arm64 runners build the image and start Compose
with the example configuration. The smoke test checks the container user,
audit database, health endpoint, OAuth discovery and the 401
challenge for an unsigned MCP request. CI needs no homelab credentials.

On a push to `main`, each successful container job uploads the exact image it
tested and a SHA-256 checksum as a workflow artifact for seven days. Once
both jobs pass, a separate job verifies the checksums, platforms and revisions.
Only that job gets `packages: write`. It combines both tested builds under
one GHCR tag per commit and updates `:main` if the commit is still the
branch tip. No runner connects to the VM.

### Deploy an artifact over SSH as a fallback

From a successful **CI and delivery** run on `main`, download the artifact for
the desired commit and the VM's CPU (`uname -m` on the VM gives `x86_64` for
`amd64` or `aarch64` for `arm64`). Extract it into an empty directory.
From that directory on your machine, with the VM configured as above:

```bash
host=my-edge-vm    # your SSH alias
shasum -a 256 -c edge-mcp-*.tar.gz.sha256 &&
  ssh "$host" 'docker load && cd edge-mcp && EDGE_MCP_IMAGE=edge-mcp:local docker compose up -d --no-build --pull never --wait' < edge-mcp-*.tar.gz
```

Adjust the remote directory if necessary. Keep the VM's Compose file in sync
with the selected revision. The archive contains the `edge-mcp:local` image
only. The VM keeps its own configuration and audit data.
To roll back the image, repeat with a previous successful artifact.

## OpenClaw group chat (`agent_chat_history`)

The tool reads group transcripts from the separate Ampersand export helper
on the OpenClaw host. A local exporter writes the files that the helper
serves. Neither the helper nor edge-mcp needs a Gateway credential. The tool
can't post or execute anything. See the [HTTP contract](docs/openclaw-chat-api.md).

By default, `{"chat": "ampersand_ops"}` returns the latest 20 user and assistant
messages, oldest first, subject to the configured limits. Set `include_tools`
to `true` to also read tool calls and results, paired by `call_id`. These can
contain sensitive data. Any caller with access to the tool can request them.
The audit log records arguments and result size, never the returned text.

When a response includes `older`, pass it as `cursor` with the same chat and
`include_tools` setting to fetch the preceding page. Stop when `older` is absent.
A page can exceed `limit` to keep one stored message's rows together.

### Connect the export helper

1. Allow the edge VM to reach the helper over Tailscale. The example uses
   port 18962. The helper must accept `max_chars` on every request.
2. Put the helper's bearer token from `~/.config/ampersand-export/server-token`
   on the OpenClaw host into the VM's `.env` as `AMPERSAND_EXPORT_TOKEN`.
   An existing variable such as `OC_CHAT_HELPER_TOKEN` also works if it holds
   the export token and `credential_env` matches.
3. Copy just the `agent_chat_history` entry from `tools.example.yaml` into the
   VM's `tools.yaml` under `tools`. Set `target` to the helper's tailnet URL
   and list only the names you want to expose from the helper's `GET /v1/chats`.
   New topics require an explicit allowlist entry.
4. Set `enabled: true` and recreate the container with the updated image and
   configuration.

Upgrading from the version that paired edge-mcp with the Gateway directly:
edge-mcp now refuses to start while `tools.yaml` still has `identity_file` or
a `chats` map of session keys, so update the entry before deploying. Then
revoke the old device on the OpenClaw host (`openclaw devices revoke` or
`openclaw devices remove`) and delete the VM's `openclaw/` folder.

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
