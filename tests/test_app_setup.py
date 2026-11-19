"""One-click GitHub App creation through /setup (GitHub's manifest flow)."""
import html
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from secondlook import app_setup
from secondlook.config import get_settings

CREDS = {"id": 4242, "slug": "second-look-acme", "pem": "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----\n",
         "webhook_secret": "whsec", "client_id": "Iv1.x", "client_secret": "cs", "html_url": "https://github.com/apps/second-look-acme",
         "owner": {"login": "acme"}}


@pytest.fixture
def fresh(monkeypatch, database):
    for var in ("GITHUB_APP_ID", "GITHUB_PRIVATE_KEY", "GITHUB_PRIVATE_KEY_PATH", "GITHUB_WEBHOOK_SECRET", "GITHUB_APP_SLUG",
                "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DASHBOARD_TOKEN", "admintok")
    monkeypatch.setenv("PUBLIC_URL", "https://sl.example.com")
    monkeypatch.setenv("SECONDLOOK_SKIP_MIGRATE", "1")
    database.execute("DELETE FROM app_credentials")
    database.execute("DELETE FROM setup_states")
    get_settings.cache_clear()
    yield database
    import os
    for var in app_setup._ENV.values():  # load_into_env writes os.environ directly
        os.environ.pop(var, None)
    get_settings.cache_clear()


def test_manifest_points_at_this_deployment():
    m = app_setup.manifest("https://sl.example.com/")
    assert m["hook_attributes"]["url"] == "https://sl.example.com/webhooks/github"
    assert m["redirect_url"] == "https://sl.example.com/setup/callback"
    assert m["callback_urls"] == ["https://sl.example.com/oauth/callback"]
    assert m["default_permissions"]["pull_requests"] == "write" and "pull_request" in m["default_events"]
    assert m["public"] is False


def test_setup_needs_the_dashboard_token(fresh):
    from secondlook.app import app

    with TestClient(app, base_url="https://testserver") as c:
        assert c.get("/setup").status_code == 401
        assert c.get("/setup?token=wrong").status_code == 401


def test_full_flow_creates_and_stores_the_app(fresh, monkeypatch):
    from secondlook.app import app

    with TestClient(app, base_url="https://testserver") as c:
        page = c.get("/setup?token=admintok")
        assert page.status_code == 200 and "Create GitHub App" in page.text
        state = re.search(r"settings/apps/new\?state=([\w-]+)", page.text).group(1)
        manifest = json.loads(html.unescape(re.search(r'name="manifest" value="([^"]+)"', page.text).group(1)))
        assert manifest["hook_attributes"]["url"] == "https://sl.example.com/webhooks/github"

        assert c.get("/setup/callback?code=abc&state=forged", follow_redirects=False).status_code == 400

        real = app_setup.exchange

        def fake_exchange(code, *, http=None):
            transport = httpx.MockTransport(lambda req: httpx.Response(201, json=CREDS)
                                            if req.url.path == f"/app-manifests/{code}/conversions" else httpx.Response(404))
            return real(code, http=httpx.Client(transport=transport))

        monkeypatch.setattr(app_setup, "exchange", fake_exchange)
        r = c.get(f"/setup/callback?code=abc&state={state}", follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"] == "/setup"
        # The state is single-use.
        assert c.get(f"/setup/callback?code=abc&state={state}", follow_redirects=False).status_code == 302  # already set up

        s = get_settings()
        assert s.app_id == "4242" and s.app_slug == "second-look-acme" and s.webhook_secret == "whsec"
        assert "BEGIN RSA PRIVATE KEY" in s.private_key
        done = c.get("/setup?token=admintok")
        assert "Connected to GitHub" in done.text and "second-look-acme/installations/new" in done.text
    row = fresh.fetchone("SELECT app_id, owner FROM app_credentials")
    assert row == {"app_id": "4242", "owner": "acme"}


def test_stored_credentials_load_at_start_and_env_wins(fresh, monkeypatch):
    fresh.execute("INSERT INTO app_credentials (app_id, slug, private_key, webhook_secret) VALUES ('7', 'sl', 'pem', 'sec')")
    assert app_setup.load_into_env() is True
    assert get_settings().app_id == "7" and get_settings().webhook_secret == "sec"
    monkeypatch.setenv("GITHUB_APP_ID", "99")
    monkeypatch.setenv("GITHUB_PRIVATE_KEY", "envpem")
    assert app_setup.load_into_env() is False
