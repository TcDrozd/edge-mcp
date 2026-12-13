"""edge-mcp-openclaw-pair: give edge-mcp its own read-only device on an OpenClaw Gateway.

    edge-mcp-openclaw-pair init    # make a device key (identity file, chmod 600)
    edge-mcp-openclaw-pair pair    # ask the gateway to pair it; run again after approving
    edge-mcp-openclaw-pair check   # prove the device token is read-only and can see each chat

The gateway URL, identity file and chats come from the agent_chat_history entry
in tools.yaml. `pair` asks for the gateway's shared token at a hidden prompt and
uses it for that one connection only; it is never written anywhere. After
approval the gateway issues a device token limited to operator.read, which is
what the server uses from then on. Nothing here prints chat contents.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
from pathlib import Path

from .openclaw_gateway import READ_SCOPE, DeviceIdentity, GatewayError, PairingRequired, open_session
from .registry import RegistryError, ToolSpec, load_tools


def _spec(tools_file: Path) -> ToolSpec:
    for spec in load_tools(tools_file):
        if spec.name == "agent_chat_history":
            return spec
    raise RegistryError(f"no agent_chat_history entry in {tools_file}")


def cmd_init(spec: ToolSpec, force: bool) -> int:
    path = Path(spec.opt("identity_file"))
    if path.exists() and not force:
        ident = DeviceIdentity.load(path)
        print(f"Identity already exists: device {ident.device_id[:16]}... (use --force to replace it)")
        return 0
    ident = DeviceIdentity.generate()
    ident.save(path)
    print(f"Wrote {path} (mode 600). Device id: {ident.device_id}")
    print("Next: edge-mcp-openclaw-pair pair")
    return 0


async def cmd_pair(spec: ToolSpec, timeout: float) -> int:
    path = Path(spec.opt("identity_file"))
    ident = DeviceIdentity.load(path)
    shared = getpass.getpass("Gateway shared token (hidden, used once, not saved): ").strip()
    if not shared:
        print("No token entered.", file=sys.stderr)
        return 2
    try:
        async with open_session(spec.target, ident, timeout=timeout, token=shared, require_read_only=False) as gw:
            issued = gw.issued_device_token
    except PairingRequired as exc:
        print("The gateway is holding a pairing request for this device.")
        print(f"  device id:  {exc.device_id}")
        print(f"  request id: {exc.request_id or '(not reported; see openclaw devices list)'}")
        print("On the OpenClaw host, check the request asks for role operator and scope operator.read only:")
        print("  openclaw devices list")
        print(f"  openclaw devices approve {exc.request_id or '<requestId>'}")
        print("Then run this command again.")
        return 3
    if not isinstance(issued, str) or not issued.strip() or issued.strip() == shared:
        print("Gateway issued no distinct device token. Check approval and use the remote endpoint.", file=sys.stderr)
        return 4
    candidate = ident.with_token(issued)
    status = await _check_device(spec, timeout, candidate)
    if status:
        return status
    candidate.save(path)
    print(f"Saved the device token to {path}.")
    return 0


async def cmd_check(spec: ToolSpec, timeout: float) -> int:
    ident = DeviceIdentity.load(Path(spec.opt("identity_file")))
    return await _check_device(spec, timeout, ident)


async def _check_device(spec: ToolSpec, timeout: float, ident: DeviceIdentity) -> int:
    try:
        async with open_session(spec.target, ident, timeout=timeout) as gw:
            print(f"Device token works; granted scopes: {', '.join(gw.granted_scopes)} (expected {READ_SCOPE} only)")
            failures = 0
            for chat, key in spec.opt("chats").items():
                try:
                    raw = await gw.call("chat.history", {"sessionKey": key, "limit": 1}, timeout=timeout)
                    count = len(raw["messages"])
                    print(f"  {chat}: readable ({'has messages' if count else 'no messages returned'})")
                except GatewayError as exc:
                    failures += 1
                    print(f"  {chat}: {exc}")
    except GatewayError as exc:
        print(f"Check failed: {exc}", file=sys.stderr)
        return 5
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="edge-mcp-openclaw-pair", description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=["init", "pair", "check"])
    parser.add_argument("--tools-file", type=Path, default=Path(os.environ.get("EDGE_MCP_TOOLS_FILE", "/config/tools.yaml")))
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--force", action="store_true", help="init: replace an existing identity")
    args = parser.parse_args(argv)
    try:
        spec = _spec(args.tools_file)
        if args.command == "init":
            return cmd_init(spec, args.force)
        return asyncio.run(cmd_pair(spec, args.timeout) if args.command == "pair" else cmd_check(spec, args.timeout))
    except (RegistryError, GatewayError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
