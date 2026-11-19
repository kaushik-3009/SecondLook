"""Create the GitHub App from the running service, in one click.

GitHub's app-manifest flow: /setup posts a manifest (name, permissions, events,
webhook URL pointing at this deployment) to github.com; the owner confirms; GitHub
redirects back to /setup/callback with a one-time code, which this service
exchanges for the App's ID, private key and webhook secret. They are stored in the
database (table app_credentials) and loaded into the process environment by both
the web service and the workers at start, so nothing has to be copied by hand.

Explicit environment variables (GITHUB_APP_ID, GITHUB_PRIVATE_KEY, ...) always win.
"""
from __future__ import annotations

import logging
import os
import secrets

import httpx

from . import db
from .config import get_settings

log = logging.getLogger(__name__)

PERMISSIONS = {"contents": "write", "metadata": "read", "pull_requests": "write", "checks": "write", "issues": "read"}
EVENTS = ["pull_request", "issue_comment", "pull_request_review_comment"]
_ENV = {"app_id": "GITHUB_APP_ID", "slug": "GITHUB_APP_SLUG", "private_key": "GITHUB_PRIVATE_KEY",
        "webhook_secret": "GITHUB_WEBHOOK_SECRET", "client_id": "GITHUB_CLIENT_ID", "client_secret": "GITHUB_CLIENT_SECRET"}


def configured_by_env() -> bool:
    return bool(os.environ.get("GITHUB_APP_ID") and (os.environ.get("GITHUB_PRIVATE_KEY") or os.environ.get("GITHUB_PRIVATE_KEY_PATH")))


def stored() -> dict | None:
    try:
        return db.fetchone("SELECT * FROM app_credentials WHERE id = 1")
    except Exception:  # noqa: BLE001 - before migrations, or no database yet
        return None


def load_into_env() -> bool:
    """Called at start by web and worker. Returns True if stored credentials were applied."""
    if configured_by_env():
        return False
    row = stored()
    if not row:
        return False
    for col, var in _ENV.items():
        if row.get(col) and not os.environ.get(var):
            os.environ[var] = row[col]
    get_settings.cache_clear()
    log.info("using GitHub App %s (%s) created through /setup", row["slug"], row["app_id"])
    return True


def manifest(public_url: str, name: str = "Second Look") -> dict:
    base = public_url.rstrip("/")
    return {
        "name": name,
        "url": base,
        "hook_attributes": {"url": f"{base}/webhooks/github", "active": True},
        "redirect_url": f"{base}/setup/callback",
        "callback_urls": [f"{base}/oauth/callback"],
        "setup_url": f"{base}/",
        "description": "Reviews pull requests and comments only on bugs it can prove with a failing test.",
        "public": False,
        "default_permissions": PERMISSIONS,
        "default_events": EVENTS,
    }


def new_state() -> str:
    state = secrets.token_urlsafe(24)
    db.execute("DELETE FROM setup_states WHERE created_at < now() - interval '1 hour'")
    db.execute("INSERT INTO setup_states (state) VALUES (%s)", (state,))
    return state


def consume_state(state: str) -> bool:
    row = db.fetchone("DELETE FROM setup_states WHERE state = %s AND created_at > now() - interval '1 hour' RETURNING state",
                      (state or "",))
    return row is not None


def exchange(code: str, *, http: httpx.Client | None = None) -> dict:
    """Trade the manifest code for the new App's credentials and store them."""
    api = get_settings().github_api.rstrip("/")
    client = http or httpx.Client(timeout=30)
    r = client.post(f"{api}/app-manifests/{code}/conversions", headers={"Accept": "application/vnd.github+json"})
    r.raise_for_status()
    d = r.json()
    row = {"app_id": str(d["id"]), "slug": d["slug"], "private_key": d["pem"], "webhook_secret": d["webhook_secret"],
           "client_id": d.get("client_id"), "client_secret": d.get("client_secret"), "html_url": d.get("html_url"),
           "owner": (d.get("owner") or {}).get("login")}
    db.execute(
        """INSERT INTO app_credentials (id, app_id, slug, private_key, webhook_secret, client_id, client_secret, html_url, owner)
           VALUES (1, %(app_id)s, %(slug)s, %(private_key)s, %(webhook_secret)s, %(client_id)s, %(client_secret)s,
                   %(html_url)s, %(owner)s)
           ON CONFLICT (id) DO NOTHING""", row)
    load_into_env()
    return row
