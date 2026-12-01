"""Sign-in: WorkOS AuthKit as the authorization server, this app as resource server.

AuthKit handles the whole OAuth dance (CIMD/DCR, PKCE, refresh). This server
only verifies the JWTs AuthKit mints, and on top of the standard checks
(signature, issuer, audience, expiry) it allows exactly one human: you.
"""

from __future__ import annotations

import logging

from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.jwt import JWTVerifier
from fastmcp.server.auth.providers.workos import AuthKitProvider

from .config import Settings

log = logging.getLogger(__name__)

# WorkOS marks tokens issued to an autonomous agent (no human in the loop)
# with this sub_profile. We only accept tokens from a person signing in.
AGENT_SUB_PROFILE = "ai_agent"


class OwnerOnlyJWTVerifier(JWTVerifier):
    """A JWTVerifier that also requires sub == owner and rejects agent tokens."""

    def __init__(self, *, owner_sub: str, **kwargs):
        super().__init__(**kwargs)
        self.owner_sub = owner_sub

    async def load_access_token(self, token: str) -> AccessToken | None:
        access = await super().load_access_token(token)
        if access is None:
            return None
        return self.check_owner(access)

    def check_owner(self, access: AccessToken) -> AccessToken | None:
        claims = access.claims or {}
        if claims.get("sub") != self.owner_sub:
            log.warning("Rejected token: subject is not the owner")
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
        owner_sub=settings.owner_sub,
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
