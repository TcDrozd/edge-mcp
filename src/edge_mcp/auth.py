"""Sign-in: WorkOS AuthKit as the authorization server, this app as resource server.

AuthKit handles the whole OAuth dance (CIMD/DCR, PKCE, refresh). This server
only verifies the JWTs AuthKit mints, and on top of the standard checks
(signature, issuer, audience, expiry) it allows only the WorkOS users listed in
EDGE_MCP_OWNER_SUB: typically a dedicated user the claude.ai connector signs in
as, plus your own for testing. Each keeps its own `sub`, so the audit log tells
them apart, and either can be cut off alone in WorkOS.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.jwt import JWTVerifier
from fastmcp.server.auth.providers.workos import AuthKitProvider

from .config import Settings

log = logging.getLogger(__name__)

# WorkOS marks tokens issued to an autonomous agent (no human in the loop)
# with this sub_profile. We only accept tokens from a person signing in.
AGENT_SUB_PROFILE = "ai_agent"


class OwnerOnlyJWTVerifier(JWTVerifier):
    """A JWTVerifier that also requires sub in the allowed users and rejects agent tokens."""

    def __init__(self, *, allowed_subs: Iterable[str], **kwargs):
        super().__init__(**kwargs)
        self.allowed_subs = frozenset(allowed_subs)
        if not self.allowed_subs:
            raise ValueError("allowed_subs must name at least one user")

    async def load_access_token(self, token: str) -> AccessToken | None:
        access = await super().load_access_token(token)
        if access is None:
            return None
        return self.check_owner(access)

    def check_owner(self, access: AccessToken) -> AccessToken | None:
        claims = access.claims or {}
        if claims.get("sub") not in self.allowed_subs:
            log.warning("Rejected token: subject is not an allowed user")
            return None
        if claims.get("sub_profile") == AGENT_SUB_PROFILE:
            log.warning("Rejected token: sub_profile is %s", AGENT_SUB_PROFILE)
            return None
        return access


def build_auth(settings: Settings) -> AuthKitProvider:
    # Passing our own verifier turns off AuthKitProvider's audience auto-wiring,
    # so we set the audience ourselves to the exact connector URL. Add this same
    # URL as the default Resource Indicator in the WorkOS dashboard.
    verifier = OwnerOnlyJWTVerifier(
        allowed_subs=settings.allowed_subs,
        jwks_uri=f"{settings.authkit_domain}/oauth2/jwks",
        issuer=settings.authkit_domain,
        audience=settings.resource_url,
        algorithm="RS256",
    )
    return AuthKitProvider(
        authkit_domain=settings.authkit_domain,
        base_url=settings.base_url,
        resource_name="edge-mcp",
        token_verifier=verifier,
    )
