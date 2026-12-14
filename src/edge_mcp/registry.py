"""tools.yaml loader. A tool that isn't in the file, or isn't enabled, never registers.

The file holds names, targets and allowlists only. Secrets stay in the env file:
each tool names the env var that holds its credential (`credential_env`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

# Every tool this server knows how to build. Anything else in tools.yaml is an
# error, so a typo fails loudly at startup instead of silently doing nothing.
KNOWN_TOOLS = {"ping", "homelab_status", "ha_states", "ha_history", "frigate_events", "agent_chat_history"}

# agent_chat_history names chats as the OpenClaw chat helper does (docs/openclaw-chat-api.md).
# The names go into the helper's URL path, so they stay this plain.
CHAT_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

# v1 is read-only. homelab.write is reserved for a later, gated ha_control.
ALLOWED_SCOPES = {"homelab.read"}


class RegistryError(ValueError):
    """Raised when tools.yaml is malformed or asks for something not allowed."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    enabled: bool
    scope: str
    target: str | None = None
    credential_env: str | None = None
    options: dict[str, Any] = field(default_factory=dict)

    def opt(self, key: str, default: Any = None) -> Any:
        return self.options.get(key, default)


def _check_url(tool: str, label: str, url: Any) -> str:
    if not isinstance(url, str):
        raise RegistryError(f"{tool}: {label} must be a string URL")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RegistryError(f"{tool}: {label} must be an http(s) URL, got {url!r}")
    return url.rstrip("/")


def _check_names(tool: str, key: str, value: Any, *, required: bool) -> list[str]:
    if value is None:
        if required:
            raise RegistryError(f"{tool}: '{key}' allowlist is required and must not be empty")
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise RegistryError(f"{tool}: '{key}' must be a list of names")
    if required and not value:
        raise RegistryError(f"{tool}: '{key}' allowlist must not be empty")
    if len(set(value)) != len(value):
        raise RegistryError(f"{tool}: '{key}' has duplicates")
    return value


def _check_agent_chat(name: str, options: dict[str, Any]) -> None:
    # Configs from the paired-device version fail loudly instead of half-loading.
    if "identity_file" in options:
        raise RegistryError(f"{name}: 'identity_file' is no longer used; edge-mcp now reads chats from the OpenClaw chat helper")
    chats = options.get("chats")
    if isinstance(chats, dict):
        raise RegistryError(f"{name}: 'chats' is now a list of chat names; session keys belong in the chat helper's config")
    chats = _check_names(name, "chats", chats, required=True)
    for chat in chats:
        if not CHAT_NAME.match(chat):
            raise RegistryError(f"{name}: chat name {chat!r} must be lowercase letters, digits or _")
    max_messages = options.get("max_messages", 30)
    if not isinstance(max_messages, int) or isinstance(max_messages, bool) or not 1 <= max_messages <= 50:
        raise RegistryError(f"{name}: 'max_messages' must be an integer from 1 to 50")
    max_chars = options.get("max_chars", 1500)
    if not isinstance(max_chars, int) or isinstance(max_chars, bool) or not 200 <= max_chars <= 4000:
        raise RegistryError(f"{name}: 'max_chars' must be an integer from 200 to 4000")
    options.update(chats=chats, max_messages=max_messages, max_chars=max_chars)


def _validate(name: str, raw: dict[str, Any]) -> ToolSpec:
    if name not in KNOWN_TOOLS:
        raise RegistryError(f"Unknown tool {name!r}; known tools: {sorted(KNOWN_TOOLS)}")
    if not isinstance(raw, dict):
        raise RegistryError(f"{name}: entry must be a mapping")

    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise RegistryError(f"{name}: 'enabled' must be true or false")

    scope = raw.get("scope", "homelab.read")
    if scope not in ALLOWED_SCOPES:
        raise RegistryError(f"{name}: scope {scope!r} not allowed in v1 (read-only)")

    credential_env = raw.get("credential_env")
    if credential_env is not None and not (isinstance(credential_env, str) and credential_env.isidentifier()):
        raise RegistryError(f"{name}: 'credential_env' must be an env var name")

    known_keys = {"enabled", "scope", "target", "credential_env"}
    options = {k: v for k, v in raw.items() if k not in known_keys}
    target = raw.get("target")

    # Disabled tools are still validated, so mistakes surface before you flip them on.
    if name in {"ha_states", "ha_history", "frigate_events"}:
        target = _check_url(name, "target", target)
    if name in {"ha_states", "ha_history"}:
        if not credential_env:
            raise RegistryError(f"{name}: 'credential_env' is required (a non-admin HA token)")
        options["entities"] = _check_names(name, "entities", options.get("entities"), required=True)
    if name == "ha_states":
        groups = options.get("groups") or {}
        if not isinstance(groups, dict):
            raise RegistryError("ha_states: 'groups' must map a group name to a list of entities")
        for group, members in groups.items():
            members = _check_names(name, f"groups.{group}", members, required=True)
            stray = set(members) - set(options["entities"])
            if stray:
                raise RegistryError(f"ha_states: group {group!r} lists entities not in 'entities': {sorted(stray)}")
            if group in options["entities"]:
                raise RegistryError(f"ha_states: group name {group!r} collides with an entity id")
        options["groups"] = groups
    if name == "ha_history":
        max_hours = options.get("max_hours", 24)
        if not isinstance(max_hours, int) or not 1 <= max_hours <= 168:
            raise RegistryError("ha_history: 'max_hours' must be an integer from 1 to 168")
        options["max_hours"] = max_hours
    if name == "frigate_events":
        options["cameras"] = _check_names(name, "cameras", options.get("cameras"), required=True)
        options["labels"] = _check_names(name, "labels", options.get("labels"), required=True)
        max_events = options.get("max_events", 20)
        if not isinstance(max_events, int) or not 1 <= max_events <= 100:
            raise RegistryError("frigate_events: 'max_events' must be an integer from 1 to 100")
        options["max_events"] = max_events
    if name == "agent_chat_history":
        target = _check_url(name, "target", target)
        if not credential_env:
            raise RegistryError(f"{name}: 'credential_env' is required (the chat helper's bearer token)")
        _check_agent_chat(name, options)
    if name == "homelab_status":
        watchers = options.get("watchers")
        if not isinstance(watchers, dict) or not watchers:
            raise RegistryError("homelab_status: 'watchers' must map a watcher name to its status URL")
        options["watchers"] = {str(k): _check_url(name, f"watchers.{k}", v) for k, v in watchers.items()}

    return ToolSpec(
        name=name,
        enabled=enabled,
        scope=scope,
        target=target,
        credential_env=credential_env,
        options=options,
    )


def load_tools(path: Path) -> list[ToolSpec]:
    """Load and validate every entry. Returns all specs, enabled or not."""
    if not path.exists():
        raise RegistryError(f"tools file not found: {path}")
    data = yaml.safe_load(path.read_text()) or {}
    tools = data.get("tools")
    if not isinstance(tools, dict):
        raise RegistryError("tools.yaml must have a top-level 'tools:' mapping")
    return [_validate(str(name), raw or {}) for name, raw in tools.items()]
