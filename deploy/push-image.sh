#!/usr/bin/env bash
# Build the edge-mcp image on this machine and load it on the edge VM over SSH,
# so the VM never builds. Small cloud VMs (1 GB RAM, a fraction of a CPU) can
# stall for many minutes on `docker compose up --build`.
#
# Usage:   deploy/push-image.sh <ssh-host> [remote-dir]
#   ssh-host    an SSH alias or user@host; must be able to run docker there
#   remote-dir  the repo checkout on the VM (default: edge-mcp, relative to home)
#
# It builds the commit you have checked out (it warns if the tree is dirty),
# for the VM's CPU (asked over SSH), tags it edge-mcp:local, and restarts the
# container with --no-build. Config changes (docker-compose.yml, .env,
# tools.yaml) still reach the VM through `git pull` and your own edits there.
set -euo pipefail

host=${1:?usage: deploy/push-image.sh <ssh-host> [remote-dir]}
remote_dir=${2:-edge-mcp}
remote_dir=${remote_dir#\~/}   # "~/x" would be quoted literally below; ssh starts in home anyway
image=edge-mcp:local

cd "$(dirname "$0")/.."

if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
    echo "warning: uncommitted changes; the image will include them" >&2
fi
rev=$(git rev-parse --short HEAD)

case "$(ssh "$host" uname -m)" in
    x86_64) platform=linux/amd64 ;;
    aarch64 | arm64) platform=linux/arm64 ;;
    *) echo "unknown VM architecture" >&2; exit 1 ;;
esac

echo "==> building $image ($rev) for $platform"
docker buildx build --platform "$platform" \
    --label "org.opencontainers.image.revision=$rev" \
    -t "$image" --load .

echo "==> sending to $host"
docker save "$image" | gzip -1 | ssh "$host" 'gunzip | docker load'

echo "==> restarting on $host"
# Use the image just loaded even when the VM's .env normally selects GHCR.
# shellcheck disable=SC2029  # Quote both local values for the remote shell.
ssh "$host" "cd $(printf %q "$remote_dir") && EDGE_MCP_IMAGE=$image docker compose up -d --no-build --pull never"

echo "==> done; the VM now runs $rev"
