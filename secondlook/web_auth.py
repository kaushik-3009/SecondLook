"""Sign in with GitHub for the dashboard (hosted, multi-tenant mode).

Flow: /login -> GitHub OAuth (the GitHub App's own client id/secret) -> /oauth/callback.
The user's token is used once, to list the installations of this app they can access, and
then dropped; the browser keeps only a signed, expiring session cookie with their login and
installation ids. Every dashboard query is scoped to those installations.

Access levels (`viewer`):
  admin   - DASHBOARD_TOKEN presented (?token= / cookie / bearer): sees everything
  user    - valid session cookie: sees their installations only
  open    - neither OAuth nor a dashboard token configured (local development)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

SESSION_COOKIE = "sl_session"
STATE_COOKIE = "sl_oauth_state"
SESSION_TTL = 8 * 3600


@dataclass
class Viewer:
    kind: str                      # admin | user | open
    login: str = ""
    installations: list | None = None   # [{"id": int, "account": str}]; None = all

    @property
    def scope(self) -> list[int] | None:
        return None if self.kind in ("admin", "open") else [i["id"] for i in (self.installations or [])]


def _env(k: str, d: str = "") -> str:
    return os.environ.get(k, d) or d


def oauth_configured() -> bool:
    return bool(_env("GITHUB_CLIENT_ID") and _env("GITHUB_CLIENT_SECRET") and _env("SESSION_SECRET"))


def _key() -> bytes:
    return hashlib.sha256(("secondlook-session:" + _env("SESSION_SECRET")).encode()).digest()


def sign(data: dict, ttl: int = SESSION_TTL) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({**data, "exp": int(time.time()) + ttl}, separators=(",", ":")).encode()).decode().rstrip("=")
    mac = base64.urlsafe_b64encode(hmac.new(_key(), payload.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    return f"{payload}.{mac}"


def unsign(token: str | None) -> dict | None:
    if not token or "." not in token or not _env("SESSION_SECRET"):
        return None
    payload, mac = token.rsplit(".", 1)
    good = base64.urlsafe_b64encode(hmac.new(_key(), payload.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    if not hmac.compare_digest(mac, good):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return None
    return data if data.get("exp", 0) > time.time() else None


def viewer(request, dashboard_token: str | None) -> Viewer | None:
    given = request.query_params.get("token") or request.cookies.get("sl_token") or \
        request.headers.get("authorization", "").removeprefix("Bearer ")
    if dashboard_token and given and secrets.compare_digest(given, dashboard_token):
        return Viewer("admin", "admin")
    sess = unsign(request.cookies.get(SESSION_COOKIE))
    if sess:
        return Viewer("user", sess.get("login", ""), sess.get("inst", []))
    if not dashboard_token and not oauth_configured():
        return Viewer("open")
    return None


def authorize_url(redirect_uri: str) -> tuple[str, str]:
    state = secrets.token_urlsafe(24)
    q = urlencode({"client_id": _env("GITHUB_CLIENT_ID"), "redirect_uri": redirect_uri, "state": state,
                   "allow_signup": "true"})
    return f"{_env('GITHUB_WEB_URL', 'https://github.com')}/login/oauth/authorize?{q}", sign({"state": state}, ttl=600)


def exchange_code(code: str, redirect_uri: str, http: httpx.Client | None = None) -> str:
    http = http or httpx.Client(timeout=30)
    r = http.post(f"{_env('GITHUB_WEB_URL', 'https://github.com')}/login/oauth/access_token",
                  data={"client_id": _env("GITHUB_CLIENT_ID"), "client_secret": _env("GITHUB_CLIENT_SECRET"),
                        "code": code, "redirect_uri": redirect_uri},
                  headers={"Accept": "application/json"})
    tok = r.json().get("access_token") if r.status_code == 200 else None
    if not tok:
        raise PermissionError("GitHub did not issue a token")
    return tok


def load_identity(user_token: str, http: httpx.Client | None = None) -> dict:
    """Login + this app's installations the user can access. The token is not kept."""
    api = _env("GITHUB_API_URL", "https://api.github.com")
    http = http or httpx.Client(timeout=30)
    h = {"Authorization": f"Bearer {user_token}", "Accept": "application/vnd.github+json",
         "X-GitHub-Api-Version": "2022-11-28"}
    login = http.get(f"{api}/user", headers=h).json()["login"]
    inst, page = [], 1
    while True:
        d = http.get(f"{api}/user/installations", headers=h, params={"per_page": 100, "page": page}).json()
        for i in d.get("installations", []):
            inst.append({"id": i["id"], "account": (i.get("account") or {}).get("login", "")})
        if len(d.get("installations", [])) < 100:
            break
        page += 1
    return {"login": login, "inst": inst}
