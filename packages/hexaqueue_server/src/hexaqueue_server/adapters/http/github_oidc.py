"""GitHub Actions OIDC JWT acquisition helper for HTTP controller clients.

Notes/Architectural Intent:
    Obtains short-lived GitHub Actions OIDC ID tokens from
    ``ACTIONS_ID_TOKEN_REQUEST_URL`` using ``ACTIONS_ID_TOKEN_REQUEST_TOKEN``
    for ``X-Hexaqueue-GitHub-OIDC`` submission attribution. Never reads or
    forwards raw ``GITHUB_TOKEN`` or unverified actor environment variables.
"""

import os
from urllib.parse import quote

import httpx

from hexaqueue_core.domain.exceptions import HexaqueueError

DEFAULT_GITHUB_OIDC_AUDIENCE = "hexaqueue"


async def fetch_github_oidc_token(
    *,
    audience: str | None = None,
    require_oidc: bool | None = None,
    timeout_seconds: float = 10.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str | None:
    """Fetch a GitHub Actions OIDC JWT when running in an OIDC-enabled workflow.

    Args:
        audience: Target OIDC audience (defaults to ``HEXAQUEUE_GITHUB_OIDC_AUDIENCE``
            or ``'hexaqueue'``).
        require_oidc: If True, raise ``HexaqueueError`` when OIDC env vars are
            missing or token retrieval fails. Defaults to ``HEXAQUEUE_REQUIRE_GITHUB_OIDC == '1'``.
        timeout_seconds: HTTP request timeout in seconds.
        transport: Optional custom ``httpx.AsyncBaseTransport`` for hermetic testing.

    Returns:
        Signed OIDC JWT string, or ``None`` if OIDC is not configured and not required.

    Raises:
        HexaqueueError: If OIDC is required or configured and token retrieval fails.
    """
    required = (
        require_oidc
        if require_oidc is not None
        else os.environ.get("HEXAQUEUE_REQUIRE_GITHUB_OIDC", "0") == "1"
    )
    request_url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "").strip()
    request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "").strip()

    if not request_url or not request_token:
        if required:
            msg = (
                "GitHub OIDC JWT is required (HEXAQUEUE_REQUIRE_GITHUB_OIDC=1) "
                "but ACTIONS_ID_TOKEN_REQUEST_URL or ACTIONS_ID_TOKEN_REQUEST_TOKEN is unset."
            )
            raise HexaqueueError(msg)
        return None

    effective_aud = (
        audience
        or os.environ.get(
            "HEXAQUEUE_GITHUB_OIDC_AUDIENCE", DEFAULT_GITHUB_OIDC_AUDIENCE
        )
    ).strip() or DEFAULT_GITHUB_OIDC_AUDIENCE
    separator = "&" if "?" in request_url else "?"
    target_url = f"{request_url}{separator}audience={quote(effective_aud, safe='')}"

    try:
        async with httpx.AsyncClient(
            timeout=timeout_seconds,
            transport=transport,
        ) as client:
            resp = await client.get(
                target_url,
                headers={
                    "Authorization": f"Bearer {request_token}",
                    "Accept": "application/json",
                },
            )
        if resp.status_code != 200:
            msg = f"Failed to obtain GitHub OIDC JWT: HTTP {resp.status_code} - {resp.text}"
            raise HexaqueueError(msg)
        payload = resp.json()
        token = (
            str(payload.get("value") or "").strip() if isinstance(payload, dict) else ""
        )
        if not token:
            msg = "GitHub OIDC response did not contain a non-empty 'value' token."
            raise HexaqueueError(msg)
        return token
    except HexaqueueError:
        raise
    except (httpx.HTTPError, OSError, ValueError) as exc:
        msg = f"Failed to fetch GitHub OIDC JWT: {exc}"
        raise HexaqueueError(msg) from exc


__all__ = [
    "DEFAULT_GITHUB_OIDC_AUDIENCE",
    "fetch_github_oidc_token",
]
