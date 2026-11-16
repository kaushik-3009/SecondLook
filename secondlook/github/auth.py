"""GitHub App authentication: app JWT -> per-installation access tokens (cached)."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import httpx
import jwt

from ..config import get_settings
from .errors import GitHubError


def app_jwt(app_id: str, private_key: str, now: float | None = None) -> str:
    now = int(now or time.time())
    # iat backdated 60s for clock drift; GitHub caps exp at 10 minutes.
    return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}, private_key, algorithm="RS256")


@dataclass
class _Token:
    token: str
    expires_at: float


class InstallationTokenCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens: dict[int, _Token] = {}

    def get(self, installation_id: int) -> str:
        with self._lock:
            t = self._tokens.get(installation_id)
            if t and t.expires_at - time.time() > 300:
                return t.token
        s = get_settings()
        if not (s.app_id and s.private_key):
            raise RuntimeError("GITHUB_APP_ID and GITHUB_PRIVATE_KEY(_PATH) must be set")
        r = httpx.post(
            f"{s.github_api}/app/installations/{installation_id}/access_tokens",
            headers={
                "Authorization": f"Bearer {app_jwt(s.app_id, s.private_key)}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=30,
        )
        if r.status_code >= 400:
            # 404/403: installation deleted or suspended. Surface as GitHubError so
            # callers' per-installation handling (and non-retry of 4xx) applies.
            raise GitHubError(r.status_code, f"installation token: {r.text[:200]}")
        data = r.json()
        from datetime import datetime

        exp = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00")).timestamp()
        with self._lock:
            self._tokens[installation_id] = _Token(data["token"], exp)
        return data["token"]

    def invalidate(self, installation_id: int) -> None:
        with self._lock:
            self._tokens.pop(installation_id, None)


tokens = InstallationTokenCache()
