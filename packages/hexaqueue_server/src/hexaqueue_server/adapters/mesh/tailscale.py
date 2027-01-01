"""Tailscale OAuth-backed single-use ephemeral worker key minter.

Notes/Architectural Intent:
    Exchanges a Tailscale OAuth client credential (loaded at runtime from
    ``SecretStorePort``, typically OCI Vault) for a short-lived bearer token and
    mints single-use, ephemeral, preauthorized ``tag:hq-worker`` auth keys via
    the Tailscale v2 API. Designed for zero static auth keys across multi-CSP
    autoscaling (OCI, GCP, AWS, Azure).
"""

import asyncio
import re
import time
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.mesh import MeshAuthKey
from hexaqueue_core.ports.mesh import MeshAuthKeyPort
from hexaqueue_core.ports.secrets import SecretStorePort

_DEFAULT_BASE_URL = "https://api.tailscale.com"
_TOKEN_EXPIRY_BUFFER_SECONDS = 60.0
_INVALID_DESC_CHARS_RE = re.compile(r"[^A-Za-z0-9 _-]+")


def _sanitize_key_description(description: str) -> str:
    """Normalize key description to Tailscale-allowed characters and max length."""
    cleaned = _INVALID_DESC_CHARS_RE.sub("-", description).strip(" -_")
    return (cleaned or "hexaqueue-worker")[:50]


class TailscaleOAuthKeyAdapter(MeshAuthKeyPort):
    """Mint single-use ephemeral Tailscale auth keys using OAuth credentials.

    Args:
        secret_store: ``SecretStorePort`` supplying the Tailscale OAuth secret
            (and optionally the OAuth client ID).
        client_id: Non-secret Tailscale OAuth client ID string (or ``None`` when
            ``client_id_secret_ref`` is provided).
        client_id_secret_ref: Optional vault reference for reading the client ID.
        client_secret_ref: Vault reference for the Tailscale OAuth client secret.
        tailnet: Tailnet identifier (e.g. ``example.ts.net`` or ``-``).
        base_url: Tailscale API base URL (defaults to ``https://api.tailscale.com``).
        http_client: Optional injected ``httpx.AsyncClient`` for testing/reuse.
        timeout_seconds: Request timeout for OAuth and key-minting calls.
        clock: Optional monotonic clock callable for deterministic tests.

    Notes/Architectural Intent:
        Caches only the short-lived OAuth bearer token in memory under an
        ``asyncio.Lock``. Never logs or includes the OAuth client secret, bearer
        token, or minted auth key in exception messages.
    """

    def __init__(
        self,
        *,
        secret_store: SecretStorePort,
        client_secret_ref: str,
        client_id: str | None = None,
        client_id_secret_ref: str | None = None,
        tailnet: str = "-",
        base_url: str = _DEFAULT_BASE_URL,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 15.0,
        clock: Any = time.monotonic,
    ) -> None:
        if not client_id and not client_id_secret_ref:
            msg = "Either client_id or client_id_secret_ref must be provided"
            raise ValueError(msg)
        if not client_secret_ref.strip():
            msg = "client_secret_ref cannot be empty"
            raise ValueError(msg)
        if not tailnet.strip():
            msg = "tailnet cannot be empty"
            raise ValueError(msg)

        self._secret_store = secret_store
        self._client_id = client_id.strip() if client_id else None
        self._client_id_secret_ref = (
            client_id_secret_ref.strip() if client_id_secret_ref else None
        )
        self._client_secret_ref = client_secret_ref.strip()
        self._tailnet = tailnet.strip()
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds
        self._clock = clock

        self._token_lock = asyncio.Lock()
        self._cached_token: SecretStr | None = None
        self._token_expires_at: float = 0.0

    async def _resolve_client_id(self) -> str:
        """Resolve the Tailscale OAuth client ID from literal or vault."""
        if self._client_id:
            return self._client_id
        if self._client_id_secret_ref is None:
            msg = "Tailscale OAuth client ID is not configured"
            raise HexaqueueError(msg)
        secret_val = await self._secret_store.get_secret(self._client_id_secret_ref)
        resolved = secret_val.get_secret_value().strip()
        if not resolved:
            msg = "Tailscale OAuth client ID secret resolved to empty value"
            raise HexaqueueError(msg)
        return resolved

    async def _post_form(self, url: str, data: dict[str, str]) -> httpx.Response:
        """Execute a form-encoded POST using the injected or ephemeral client."""
        if self._http_client is not None:
            return await self._http_client.post(
                url, data=data, timeout=self._timeout_seconds
            )
        async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
            return await client.post(url, data=data)

    async def _post_json(
        self, url: str, headers: dict[str, str], payload: dict[str, Any]
    ) -> httpx.Response:
        """Execute a JSON POST using the injected or ephemeral client."""
        if self._http_client is not None:
            return await self._http_client.post(
                url, headers=headers, json=payload, timeout=self._timeout_seconds
            )
        async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
            return await client.post(url, headers=headers, json=payload)

    async def _get_access_token(self, *, force_refresh: bool = False) -> SecretStr:
        """Return a cached or freshly exchanged Tailscale OAuth bearer token."""
        async with self._token_lock:
            now = float(self._clock())
            if (
                not force_refresh
                and self._cached_token is not None
                and now < (self._token_expires_at - _TOKEN_EXPIRY_BUFFER_SECONDS)
            ):
                return self._cached_token

            client_id = await self._resolve_client_id()
            client_secret = await self._secret_store.get_secret(self._client_secret_ref)
            token_url = f"{self._base_url}/api/v2/oauth/token"
            try:
                response = await self._post_form(
                    token_url,
                    data={
                        "grant_type": "client_credentials",
                        "client_id": client_id,
                        "client_secret": client_secret.get_secret_value(),
                        "scope": "auth_keys",
                    },
                )
            except httpx.HTTPError as err:
                msg = f"Tailscale OAuth token request failed: {err}"
                raise HexaqueueError(msg) from err

            if response.status_code >= 400:
                msg = (
                    f"Tailscale OAuth token exchange returned HTTP "
                    f"{response.status_code}"
                )
                raise HexaqueueError(msg)

            try:
                body = response.json()
            except ValueError as err:
                msg = "Tailscale OAuth token response was not valid JSON"
                raise HexaqueueError(msg) from err

            access_token = body.get("access_token")
            expires_in = body.get("expires_in", 3600)
            if not isinstance(access_token, str) or not access_token.strip():
                msg = "Tailscale OAuth token response missing access_token"
                raise HexaqueueError(msg)

            ttl = float(expires_in) if isinstance(expires_in, (int, float)) else 3600.0
            self._cached_token = SecretStr(access_token.strip())
            self._token_expires_at = float(self._clock()) + max(ttl, 0.0)
            return self._cached_token

    async def mint_worker_key(
        self,
        *,
        description: str = "hexaqueue-worker",
        tags: Sequence[str] = ("tag:hq-worker",),
        ttl_seconds: int = 3600,
    ) -> MeshAuthKey:
        """Mint a fresh single-use ephemeral Tailscale worker auth key.

        Args:
            description: Non-secret audit description attached to the key.
            tags: ACL tags to enforce on joining devices (each prefixed ``tag:``).
            ttl_seconds: Lifetime of the unused key in seconds (``[60, 86400]``).

        Returns:
            ``MeshAuthKey`` containing secret key material and non-secret metadata.

        Raises:
            HexaqueueError: If parameters are invalid, OAuth exchange fails, or
                Tailscale rejects the key-creation request.
        """
        if not (60 <= ttl_seconds <= 86400):
            msg = f"ttl_seconds must be between 60 and 86400, got {ttl_seconds}"
            raise HexaqueueError(msg)

        tag_tuple = tuple(tags)
        if not tag_tuple or any(
            not t.startswith("tag:") or len(t) <= 4 for t in tag_tuple
        ):
            msg = f"Invalid Tailscale ACL tags: {tag_tuple!r}"
            raise HexaqueueError(msg)

        encoded_tailnet = quote(self._tailnet, safe="")
        keys_url = f"{self._base_url}/api/v2/tailnet/{encoded_tailnet}/keys"
        payload: dict[str, Any] = {
            "capabilities": {
                "devices": {
                    "create": {
                        "reusable": False,
                        "ephemeral": True,
                        "preauthorized": True,
                        "tags": list(tag_tuple),
                    }
                }
            },
            "expirySeconds": ttl_seconds,
            "description": _sanitize_key_description(description),
        }

        token = await self._get_access_token()
        response = await self._call_keys_endpoint(keys_url, token, payload)
        if response.status_code == 401:
            token = await self._get_access_token(force_refresh=True)
            response = await self._call_keys_endpoint(keys_url, token, payload)

        if response.status_code >= 400:
            msg = f"Tailscale key mint request returned HTTP {response.status_code}"
            raise HexaqueueError(msg)

        try:
            body = response.json()
        except ValueError as err:
            msg = "Tailscale key mint response was not valid JSON"
            raise HexaqueueError(msg) from err

        raw_key = body.get("key")
        key_id = body.get("id")
        if not isinstance(raw_key, str) or not raw_key.strip():
            msg = "Tailscale key mint response missing key material"
            raise HexaqueueError(msg)
        if not isinstance(key_id, str) or not key_id.strip():
            msg = "Tailscale key mint response missing key id"
            raise HexaqueueError(msg)

        expires_raw = body.get("expires")
        expires_at: datetime | None = None
        if isinstance(expires_raw, str) and expires_raw.strip():
            try:
                expires_at = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
            except ValueError:
                expires_at = None

        return MeshAuthKey(
            key=SecretStr(raw_key.strip()),
            key_id=key_id.strip(),
            tags=tag_tuple,
            ephemeral=True,
            reusable=False,
            preauthorized=True,
            expires_at=expires_at,
            description=description,
        )

    async def _call_keys_endpoint(
        self,
        keys_url: str,
        token: SecretStr,
        payload: dict[str, Any],
    ) -> httpx.Response:
        """POST to the Tailscale keys endpoint with bearer auth."""
        headers = {
            "Authorization": f"Bearer {token.get_secret_value()}",
            "Content-Type": "application/json",
        }
        try:
            return await self._post_json(keys_url, headers=headers, payload=payload)
        except httpx.HTTPError as err:
            msg = f"Tailscale key mint request failed: {err}"
            raise HexaqueueError(msg) from err


__all__ = [
    "TailscaleOAuthKeyAdapter",
]
