"""GitHub OAuth Device Flow adapter for linking operator identities.

Notes/Architectural Intent:
    Uses OAuth 2.0 Device Authorization Grant (RFC 8628) so operators running
    Hexaqueue over Tailscale Serve or SSH tunnels can link their GitHub account
    (`id` + `login`) without exposing a public OAuth callback URL. Access tokens
    are used transiently in memory to fetch `/user` and are never persisted or
    returned to callers.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from hexaqueue_dashboard.domain.rbac import (
    DeviceFlowPollResult,
    DeviceFlowStartResult,
    ExternalUserIdentity,
)
from hexaqueue_dashboard.ports.rbac import ExternalIdentityProviderPort

DEFAULT_DEVICE_CODE_URL = "https://github.com/login/device/code"
DEFAULT_TOKEN_URL = "https://github.com/login/oauth/access_token"  # noqa: S105
DEFAULT_USER_API_URL = "https://api.github.com/user"
DEFAULT_SCOPE = "read:user"

HttpJsonPostFn = Callable[[str, dict[str, str]], dict[str, Any]]
HttpJsonGetFn = Callable[[str, dict[str, str]], dict[str, Any]]


def _validate_https_url(url: str) -> str:
    """Ensure outbound OAuth/API URLs strictly use HTTPS."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise ValueError(f"Only HTTPS URLs are permitted for GitHub OAuth: {url!r}")
    return url


def _default_post_form(url: str, data: dict[str, str]) -> dict[str, Any]:
    """Perform an HTTPS form-encoded POST expecting a JSON response."""
    safe_url = _validate_https_url(url)
    encoded = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(  # noqa: S310
        safe_url,
        data=encoded,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "hexaqueue-dashboard",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310
        raw = resp.read().decode("utf-8")
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else {}


def _default_get_json(url: str, headers: dict[str, str]) -> dict[str, Any]:
    """Perform an HTTPS GET expecting a JSON object response."""
    safe_url = _validate_https_url(url)
    req = urllib.request.Request(  # noqa: S310
        safe_url,
        headers={"Accept": "application/vnd.github+json", **headers},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310
        raw = resp.read().decode("utf-8")
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else {}


class GitHubDeviceFlowClient(ExternalIdentityProviderPort):
    """Executes GitHub OAuth Device Flow without persisting access tokens.

    Notes/Architectural Intent:
        Accepts injectable HTTP callables for hermetic unit testing while
        enforcing HTTPS-only URLs and least-privilege `read:user` scope in
        production.
    """

    def __init__(
        self,
        *,
        client_id: str | None = None,
        device_code_url: str = DEFAULT_DEVICE_CODE_URL,
        token_url: str = DEFAULT_TOKEN_URL,
        user_api_url: str = DEFAULT_USER_API_URL,
        scope: str = DEFAULT_SCOPE,
        post_form: HttpJsonPostFn | None = None,
        get_json: HttpJsonGetFn | None = None,
    ) -> None:
        """Initialize the GitHub Device Flow client.

        Args:
            client_id: GitHub OAuth App client ID (defaults to HEXAQUEUE_GITHUB_OAUTH_CLIENT_ID).
            device_code_url: HTTPS endpoint for starting device authorization.
            token_url: HTTPS endpoint for exchanging device code for an access token.
            user_api_url: HTTPS GitHub API endpoint returning authenticated user JSON.
            scope: OAuth scope requested (defaults to 'read:user').
            post_form: Optional injectable HTTPS POST helper for testing.
            get_json: Optional injectable HTTPS GET helper for testing.
        """
        raw_id = (
            client_id
            if client_id is not None
            else os.environ.get("HEXAQUEUE_GITHUB_OAUTH_CLIENT_ID", "")
        )
        self._client_id = raw_id.strip()
        self._device_code_url = _validate_https_url(device_code_url)
        self._token_url = _validate_https_url(token_url)
        self._user_api_url = _validate_https_url(user_api_url)
        self._scope = scope
        self._post_form = post_form or _default_post_form
        self._get_json = get_json or _default_get_json

    @property
    def provider_name(self) -> str:
        """Canonical provider identifier for GitHub."""
        return "github"

    @property
    def is_configured(self) -> bool:
        """Return True when a GitHub OAuth App client ID is configured."""
        return bool(self._client_id)

    def start(self) -> DeviceFlowStartResult:
        """Request a new GitHub device code and user verification code.

        Returns:
            DeviceFlowStartResult containing verification URI and user code.

        Raises:
            RuntimeError: If client ID is missing or GitHub omits required fields.
        """
        if not self._client_id:
            raise RuntimeError("HEXAQUEUE_GITHUB_OAUTH_CLIENT_ID is not configured.")
        payload = self._post_form(
            self._device_code_url,
            {"client_id": self._client_id, "scope": self._scope},
        )
        device_code = str(payload.get("device_code", "")).strip()
        user_code = str(payload.get("user_code", "")).strip()
        verification_uri = str(
            payload.get("verification_uri", "https://github.com/login/device")
        ).strip()
        if not device_code or not user_code:
            raise RuntimeError(
                "GitHub device authorization response missing device_code or user_code."
            )
        return DeviceFlowStartResult(
            device_code=device_code,
            user_code=user_code,
            verification_uri=_validate_https_url(verification_uri),
            expires_in=int(payload.get("expires_in", 900)),
            interval=int(payload.get("interval", 5)),
        )

    def poll_and_fetch_user(self, device_code: str) -> DeviceFlowPollResult:
        """Poll GitHub once for authorization and fetch only non-secret user metadata.

        Args:
            device_code: Transient device code returned by `start()`.

        Returns:
            DeviceFlowPollResult; raw access tokens are immediately discarded.
        """
        if not self._client_id:
            return DeviceFlowPollResult(
                status="error",
                error_description="HEXAQUEUE_GITHUB_OAUTH_CLIENT_ID is not configured.",
            )
        try:
            token_payload = self._post_form(
                self._token_url,
                {
                    "client_id": self._client_id,
                    "device_code": device_code,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                },
            )
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return DeviceFlowPollResult(
                status="error",
                error_description=f"GitHub token exchange failed: {type(exc).__name__}",
            )

        err = str(token_payload.get("error", "")).strip()
        if err in ("authorization_pending", "slow_down", "expired_token"):
            return DeviceFlowPollResult(
                status=err,
                error_description=str(
                    token_payload.get("error_description", "")
                ).strip()
                or None,
            )
        if err:
            return DeviceFlowPollResult(
                status="error",
                error_description=str(
                    token_payload.get("error_description", err)
                ).strip(),
            )

        # Transiently hold token strictly in local scope to call /user, then drop it.
        access_token = str(token_payload.get("access_token", "")).strip()
        if not access_token:
            return DeviceFlowPollResult(
                status="error",
                error_description="GitHub response did not include an access token.",
            )

        try:
            user_payload = self._get_json(
                self._user_api_url,
                {
                    "Authorization": f"Bearer {access_token}",
                    "User-Agent": "hexaqueue-dashboard",
                },
            )
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return DeviceFlowPollResult(
                status="error",
                error_description=f"GitHub user lookup failed: {type(exc).__name__}",
            )
        finally:
            access_token = ""

        gh_id = str(user_payload.get("id", "")).strip()
        gh_login = str(user_payload.get("login", "")).strip()
        if not gh_id or not gh_login:
            return DeviceFlowPollResult(
                status="error",
                error_description="GitHub /user response missing id or login.",
            )
        return DeviceFlowPollResult(
            status="linked",
            user=ExternalUserIdentity(external_id=gh_id, external_login=gh_login),
        )


__all__ = [
    "DEFAULT_DEVICE_CODE_URL",
    "DEFAULT_SCOPE",
    "DEFAULT_TOKEN_URL",
    "DEFAULT_USER_API_URL",
    "GitHubDeviceFlowClient",
]
