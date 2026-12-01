"""The only way tools reach the LAN: GET requests to URLs from tools.yaml.

No caller-supplied URL ever gets here. Every call has a short timeout, no
redirects (a redirect could point anywhere) and a response size cap.
"""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

MAX_RESPONSE_BYTES = 1_000_000


class LanError(RuntimeError):
    """A LAN call failed. The message is safe to show to the model."""


class LanClient:
    def __init__(self, timeout: float = 5.0, transport: httpx.AsyncBaseTransport | None = None):
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
            transport=transport,
            headers={"User-Agent": "edge-mcp"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    @staticmethod
    def credential(env_name: str | None) -> str | None:
        if not env_name:
            return None
        value = os.environ.get(env_name)
        if not value:
            raise LanError(f"credential env var {env_name} is not set")
        return value

    async def get_json(
        self,
        url: str,
        *,
        token: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            async with self._client.stream("GET", url, headers=headers, params=params) as resp:
                if resp.status_code != 200:
                    # Don't echo the body: it could be large or carry details we don't want surfaced.
                    raise LanError(f"upstream returned HTTP {resp.status_code}")
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise LanError("upstream response too large")
        except httpx.TimeoutException as exc:
            raise LanError("upstream timed out") from exc
        except httpx.HTTPError as exc:
            raise LanError(f"upstream unreachable ({type(exc).__name__})") from exc
        try:
            return json.loads(body)
        except ValueError as exc:
            raise LanError("upstream did not return JSON") from exc
