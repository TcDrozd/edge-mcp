"""A deliberately tiny, read-only client for an OpenClaw Gateway's WebSocket protocol.

It does one thing: connect as a paired device holding only `operator.read`, then
call `chat.history` for a session key that came from tools.yaml. It can't send
messages, run tools or change config: the method allowlist below is the whole
surface, and the connection refuses to continue if the Gateway reports any
scope beyond `operator.read`.

Protocol notes (from OpenClaw's docs and its gateway-client package, checked
against releases 2026.11.5 and 2026.12.9):
  - Gateway sends `connect.challenge` {nonce, ts}; the client signs a v3 payload
    "v3|deviceId|clientId|clientMode|role|scopes|signedAtMs|token|nonce|platform|deviceFamily"
    with its Ed25519 device key (base64url signature), using ts as signedAt.
  - device.id is the hex SHA-256 of the raw 32-byte public key; device.publicKey
    is that raw key, base64url without padding.
  - A paired device authenticates with the device token the Gateway issued it
    (`auth.token`); the shared gateway secret is only needed once, to pair.

Identity file (JSON, chmod 600, never committed): device_id, public_key_pem,
private_key_pem and, once paired, token. Written by `edge-mcp-openclaw-pair`.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import websockets
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from websockets.asyncio.client import connect as WebSocketConnect

PROTOCOL_VERSION = 4
READ_SCOPE = "operator.read"
CLIENT_ID = "gateway-client"  # must be one of OpenClaw's known client ids
CLIENT_MODE = "backend"
CLIENT_VERSION = "edge-mcp/0.1"
PLATFORM = "linux"
DEVICE_FAMILY = "server"

# The only RPCs this client will ever send after `connect`.
ALLOWED_METHODS = frozenset({"chat.history"})

MAX_FRAME_BYTES = 2_000_000


class GatewayError(RuntimeError):
    """A Gateway call failed. The message is safe to show to the model (no content, no secrets)."""


class _GatewayConnect(WebSocketConnect):
    def process_redirect(self, exc: Exception) -> Exception:
        # Credentials are sent after the upgrade. Only the configured endpoint
        # may receive them, even if a reverse proxy sends a redirect.
        return exc


class PairingRequired(GatewayError):
    """The Gateway hasn't approved this device yet."""

    def __init__(self, request_id: str | None, device_id: str):
        self.request_id = request_id
        self.device_id = device_id
        super().__init__("device is waiting for pairing approval on the gateway")


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class DeviceIdentity:
    device_id: str
    private_key_pem: str
    public_key_pem: str
    token: str | None = None

    @classmethod
    def generate(cls) -> "DeviceIdentity":
        key = Ed25519PrivateKey.generate()
        priv = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()
        pub = key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ).decode()
        return cls(device_id=_fingerprint(key.public_key()), private_key_pem=priv, public_key_pem=pub)

    @classmethod
    def load(cls, path: Path) -> "DeviceIdentity":
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError as exc:
            raise GatewayError("device identity file not found; run edge-mcp-openclaw-pair first") from exc
        except (OSError, ValueError) as exc:
            raise GatewayError("device identity file is unreadable") from exc
        if not isinstance(data, dict) or not isinstance(data.get("token"), (str, type(None))):
            raise GatewayError("device identity file is malformed")
        ident = cls(
            device_id=str(data.get("device_id", "")),
            private_key_pem=str(data.get("private_key_pem", "")),
            public_key_pem=str(data.get("public_key_pem", "")),
            token=data.get("token") or None,
        )
        ident.verify()
        return ident

    def verify(self) -> None:
        try:
            key = self._private_key()
        except (TypeError, ValueError) as exc:
            raise GatewayError("device identity file holds an invalid key") from exc
        if _fingerprint(key.public_key()) != self.device_id:
            raise GatewayError("device identity file: device_id doesn't match its key")

    def save(self, path: Path) -> None:
        """Write atomically with mode 600 (the file holds a private key and a bearer token)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(
                    {
                        "device_id": self.device_id,
                        "public_key_pem": self.public_key_pem,
                        "private_key_pem": self.private_key_pem,
                        "token": self.token,
                    },
                    fh,
                    indent=2,
                )
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def with_token(self, token: str) -> "DeviceIdentity":
        return DeviceIdentity(self.device_id, self.private_key_pem, self.public_key_pem, token)

    def _private_key(self) -> Ed25519PrivateKey:
        key = serialization.load_pem_private_key(self.private_key_pem.encode(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("not an Ed25519 key")
        return key

    def public_key_b64url(self) -> str:
        raw = self._private_key().public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        return _b64url(raw)

    def sign(self, payload: str) -> str:
        return _b64url(self._private_key().sign(payload.encode("utf-8")))


def _fingerprint(pub: Ed25519PublicKey) -> str:
    raw = pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()


def auth_payload_v3(
    *,
    device_id: str,
    scopes: list[str],
    signed_at_ms: int,
    token: str | None,
    nonce: str,
    client_id: str = CLIENT_ID,
    client_mode: str = CLIENT_MODE,
    role: str = "operator",
    platform: str = PLATFORM,
    device_family: str = DEVICE_FAMILY,
) -> str:
    """Mirror of buildDeviceAuthPayloadV3 in OpenClaw's gateway-client package."""
    return "|".join(
        [
            "v3",
            device_id,
            client_id,
            client_mode,
            role,
            ",".join(scopes),
            str(signed_at_ms),
            token or "",
            nonce,
            platform.strip().lower(),
            device_family.strip().lower(),
        ]
    )


def build_connect(identity: DeviceIdentity, *, nonce: str, ts: int, token: str | None) -> dict[str, Any]:
    scopes = [READ_SCOPE]
    payload = auth_payload_v3(device_id=identity.device_id, scopes=scopes, signed_at_ms=ts, token=token, nonce=nonce)
    params: dict[str, Any] = {
        "minProtocol": PROTOCOL_VERSION,
        "maxProtocol": PROTOCOL_VERSION,
        "client": {
            "id": CLIENT_ID,
            "version": CLIENT_VERSION,
            "platform": PLATFORM,
            "deviceFamily": DEVICE_FAMILY,
            "mode": CLIENT_MODE,
        },
        "role": "operator",
        "scopes": scopes,
        "caps": [],
        "userAgent": CLIENT_VERSION,
        "device": {
            "id": identity.device_id,
            "publicKey": identity.public_key_b64url(),
            "signature": identity.sign(payload),
            "signedAt": ts,
            "nonce": nonce,
        },
    }
    if token:
        params["auth"] = {"token": token}
    return {"type": "req", "id": str(uuid.uuid4()), "method": "connect", "params": params}


# GatewayError text reaches both the caller and the audit database. Never
# interpolate arbitrary response fields, including purported error codes.
_PUBLIC_CODES = frozenset({
    "FORBIDDEN", "INVALID_REQUEST", "UNAVAILABLE", "NOT_PAIRED", "PAIRING_REQUIRED",
    "AUTH_TOKEN_MISMATCH", "AUTH_DEVICE_TOKEN_MISMATCH", "AUTH_TOKEN_MISSING", "AUTH_RATE_LIMITED",
})


def _error_text(err: Any) -> tuple[str, dict]:
    if not isinstance(err, dict):
        return "unknown error", {}
    details = err.get("details") if isinstance(err.get("details"), dict) else {}
    for code in (details.get("code"), err.get("code")):
        if isinstance(code, str) and code in _PUBLIC_CODES:
            return code, details
    return "error", details


class GatewaySession:
    """One authenticated connection. Use `async with open_session(...) as s: await s.call(...)`."""

    def __init__(self, ws, granted_scopes: list[str], device_token: str | None):
        self._ws = ws
        self.granted_scopes = granted_scopes
        self.issued_device_token = device_token

    async def call(self, method: str, params: dict[str, Any], *, timeout: float) -> Any:
        if method not in ALLOWED_METHODS:
            raise GatewayError(f"method {method!r} is not allowed")
        req_id = str(uuid.uuid4())
        try:
            async with asyncio.timeout(timeout):
                await self._ws.send(json.dumps({"type": "req", "id": req_id, "method": method, "params": params}))
                while True:
                    frame = _parse(await self._ws.recv())
                    if frame.get("type") == "res" and frame.get("id") == req_id:
                        break
        except TimeoutError as exc:
            raise GatewayError("gateway timed out") from exc
        except (OSError, websockets.WebSocketException) as exc:
            raise GatewayError("gateway connection failed") from exc
        if frame.get("ok") is not True:
            code, _ = _error_text(frame.get("error"))
            raise GatewayError(f"gateway refused {method} ({code})")
        payload = frame.get("payload")
        if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
            raise GatewayError("gateway returned malformed chat history")
        return payload


def _parse(raw: Any) -> dict:
    try:
        frame = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise GatewayError("gateway sent a malformed frame") from exc
    return frame if isinstance(frame, dict) else {}


class open_session:
    """Async context manager: connect, answer the challenge, check scopes."""

    def __init__(
        self,
        url: str,
        identity: DeviceIdentity,
        *,
        timeout: float = 10.0,
        token: str | None = None,
        require_read_only: bool = True,
        connect=None,
    ):
        self.url = url
        self.identity = identity
        self.timeout = timeout
        # Normally the device token; the pairing CLI passes the shared gateway secret once.
        self.token = token if token is not None else identity.token
        # Only the one-time pairing connect (shared secret) may see a broader grant.
        self.require_read_only = require_read_only
        self._connect = connect or _GatewayConnect
        self._ws = None

    async def __aenter__(self) -> GatewaySession:
        if not self.token:
            raise GatewayError("device isn't paired yet (no device token)")
        try:
            async with asyncio.timeout(self.timeout):
                self._ws = await self._connect(
                    self.url, max_size=MAX_FRAME_BYTES, open_timeout=self.timeout, user_agent_header=CLIENT_VERSION
                )
                return await self._handshake()
        except BaseException as exc:
            # __aexit__ won't run if the handshake fails or is cancelled.
            await self._close()
            if isinstance(exc, TimeoutError):
                raise GatewayError("gateway timed out") from exc
            if isinstance(exc, (OSError, websockets.WebSocketException)):
                raise GatewayError(f"gateway unreachable ({type(exc).__name__})") from exc
            raise

    async def __aexit__(self, *exc) -> None:
        await self._close()

    async def _close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def _handshake(self) -> GatewaySession:
        ws = self._ws
        challenge = _parse(await ws.recv())
        payload = challenge.get("payload")
        if challenge.get("type") != "event" or not isinstance(payload, dict):
            raise GatewayError("gateway didn't send a valid connect challenge")
        nonce, ts = payload.get("nonce"), payload.get("ts")
        if challenge.get("event") != "connect.challenge" or not isinstance(nonce, str) or not isinstance(ts, int):
            raise GatewayError("gateway didn't send a valid connect challenge")
        req = build_connect(self.identity, nonce=nonce, ts=ts, token=self.token)
        await ws.send(json.dumps(req))
        while True:
            frame = _parse(await ws.recv())
            if frame.get("type") == "res" and frame.get("id") == req["id"]:
                break
        if frame.get("ok") is not True:
            code, details = _error_text(frame.get("error"))
            if code in {"PAIRING_REQUIRED", "NOT_PAIRED"}:
                raise PairingRequired(details.get("requestId"), self.identity.device_id)
            raise GatewayError(f"gateway refused connect ({code})")
        hello = frame.get("payload")
        if not isinstance(hello, dict) or hello.get("type") != "hello-ok" or hello.get("protocol") != PROTOCOL_VERSION:
            raise GatewayError("gateway returned an invalid handshake")
        auth = hello.get("auth")
        if not isinstance(auth, dict) or auth.get("role") != "operator":
            raise GatewayError("expected gateway operator role")
        scopes = auth.get("scopes")
        # Fail closed: this client only ever runs with read access. A broader grant
        # means the device was paired wider than intended; re-pair it read-only.
        if not isinstance(scopes, list) or (self.require_read_only and scopes != [READ_SCOPE]):
            raise GatewayError(f"unexpected gateway permissions; expected only {READ_SCOPE}")
        return GatewaySession(ws, scopes, auth.get("deviceToken"))
