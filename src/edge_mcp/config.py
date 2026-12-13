"""Runtime settings, read from environment variables only.

Secrets (LAN tokens) are never read here; each tool reads its own credential
env var by name, as listed in tools.yaml, so the config file holds no secrets.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class ConfigError(RuntimeError):
    """Raised when required settings are missing or invalid."""


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _user_ids(value: str) -> tuple[str, ...]:
    """Parse a comma-separated list of WorkOS user IDs, keeping order, dropping repeats."""
    subs = tuple(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))
    if not subs:
        raise ConfigError("EDGE_MCP_OWNER_SUB must list at least one WorkOS user ID")
    bad = [sub for sub in subs if not sub.startswith("user_")]
    if bad:
        # Only user_... IDs: agent registrations (agent_reg_...) and anything else are refused.
        raise ConfigError(
            f"EDGE_MCP_OWNER_SUB: {len(bad)} of {len(subs)} entries are not WorkOS user IDs (user_...)"
        )
    return subs


@dataclass(frozen=True)
class Settings:
    base_url: str
    authkit_domain: str
    allowed_subs: tuple[str, ...]
    tools_file: Path
    audit_db: Path
    host: str
    port: int
    enforce_scopes: bool
    lan_timeout: float
    gateway_timeout: float = 10.0

    @property
    def resource_url(self) -> str:
        """The exact connector URL. AuthKit's Resource Indicator must match it."""
        return f"{self.base_url}/mcp"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Settings":
        env = dict(os.environ if env is None else env)

        missing = [
            name
            for name in ("EDGE_MCP_BASE_URL", "EDGE_MCP_AUTHKIT_DOMAIN", "EDGE_MCP_OWNER_SUB")
            if not env.get(name)
        ]
        if missing:
            raise ConfigError(f"Missing required settings: {', '.join(missing)}")

        base_url = env["EDGE_MCP_BASE_URL"].rstrip("/")
        authkit_domain = env["EDGE_MCP_AUTHKIT_DOMAIN"].rstrip("/")
        for name, url in (("EDGE_MCP_BASE_URL", base_url), ("EDGE_MCP_AUTHKIT_DOMAIN", authkit_domain)):
            if not url.startswith("https://") and not url.startswith("http://localhost"):
                raise ConfigError(f"{name} must be https:// (http://localhost allowed for local testing)")

        allowed_subs = _user_ids(env["EDGE_MCP_OWNER_SUB"])

        try:
            port = int(env.get("EDGE_MCP_PORT", "8000"))
            lan_timeout = float(env.get("EDGE_MCP_LAN_TIMEOUT", "5"))
            gateway_timeout = float(env.get("EDGE_MCP_GATEWAY_TIMEOUT", "10"))
        except ValueError as exc:
            raise ConfigError(f"Bad numeric setting: {exc}") from exc

        return cls(
            base_url=base_url,
            authkit_domain=authkit_domain,
            allowed_subs=allowed_subs,
            tools_file=Path(env.get("EDGE_MCP_TOOLS_FILE", "/config/tools.yaml")),
            audit_db=Path(env.get("EDGE_MCP_AUDIT_DB", "/data/audit.db")),
            host=env.get("EDGE_MCP_HOST", "127.0.0.1"),
            port=port,
            enforce_scopes=_bool(env.get("EDGE_MCP_ENFORCE_SCOPES")),
            lan_timeout=lan_timeout,
            gateway_timeout=gateway_timeout,
        )
