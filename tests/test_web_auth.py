"""Sign in with GitHub + per-installation isolation of the dashboard."""
import time

import pytest
from fastapi.testclient import TestClient

from secondlook import web_auth


@pytest.fixture
def oauth_env(monkeypatch):
    monkeypatch.setenv("GITHUB_CLIENT_ID", "cid")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "csecret")
    monkeypatch.setenv("SESSION_SECRET", "s" * 32)
    monkeypatch.setenv("SECONDLOOK_SKIP_MIGRATE", "1")


def test_session_signing(oauth_env):
    tok = web_auth.sign({"login": "dev", "inst": [{"id": 1, "account": "acme"}]})
    assert web_auth.unsign(tok)["login"] == "dev"
    payload, mac = tok.rsplit(".", 1)
    assert web_auth.unsign(payload + "." + mac[:-2] + "AA") is None          # tampered signature
    assert web_auth.unsign("e30." + mac) is None                              # swapped payload
    assert web_auth.unsign(web_auth.sign({"login": "x"}, ttl=-1)) is None     # expired


def _seed(database):
    database.execute("""INSERT INTO reviews (installation_id, repo_full_name, pr_number, head_sha, status, n_posted, cost_usd)
                        VALUES (1, 'acme/api', 1, 'a', 'completed', 1, 0.01), (2, 'other/secret', 9, 'b', 'completed', 2, 0.02)""")
    return {r["repo_full_name"]: r["id"] for r in database.fetchall("SELECT id, repo_full_name FROM reviews")}


def test_tenant_isolation_and_flow(database, oauth_env, monkeypatch):
    ids = _seed(database)
    from secondlook.app import app

    monkeypatch.setattr(web_auth, "exchange_code", lambda code, uri, http=None: "user-token")
    monkeypatch.setattr(web_auth, "load_identity", lambda tok, http=None: {"login": "dev", "inst": [{"id": 1, "account": "acme"}]})
    with TestClient(app, base_url="https://testserver") as c:
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"] == "/login"
        r = c.get("/login", follow_redirects=False)
        assert r.headers["location"].startswith("https://github.com/login/oauth/authorize?client_id=cid")
        state = r.headers["location"].split("state=")[1].split("&")[0]

        assert c.get(f"/oauth/callback?code=x&state=forged", follow_redirects=False).status_code == 400
        r = c.get(f"/oauth/callback?code=x&state={state}", follow_redirects=False)
        assert r.status_code == 302 and web_auth.SESSION_COOKIE in r.cookies

        page = c.get("/").text
        assert "acme/api" in page and "other/secret" not in page and "Sign out" in page
        stats = c.get("/api/stats").json()
        assert stats["reviews"]["completed"] == 1 and stats["queue"] == {}
        assert c.get(f"/reviews/{ids['acme/api']}").status_code == 200
        assert c.get(f"/reviews/{ids['other/secret']}").status_code == 404
        assert c.get("/metrics").status_code == 401


def test_user_without_installations_gets_onboarding(database, oauth_env):
    from secondlook.app import app

    with TestClient(app, base_url="https://testserver") as c:
        c.cookies.set(web_auth.SESSION_COOKIE, web_auth.sign({"login": "newbie", "inst": []}))
        page = c.get("/").text
        assert "Install on GitHub" in page and "installations/new" in page


def test_admin_token_sees_everything(database, oauth_env, monkeypatch):
    _seed(database)
    from secondlook import app as app_mod
    from secondlook.config import get_settings
    import dataclasses

    monkeypatch.setattr(app_mod, "get_settings", lambda: dataclasses.replace(get_settings(), dashboard_token="admintok"))
    with TestClient(app_mod.app, base_url="https://testserver") as c:
        assert c.get("/api/stats?token=admintok").json()["reviews"]["completed"] == 2
        assert c.get("/metrics?token=admintok").status_code == 200
