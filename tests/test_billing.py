"""Plans, quotas and the Stripe webhook."""
import hashlib
import hmac
import json
import time

from fastapi.testclient import TestClient

from secondlook import billing, queue, webhooks, worker

from .test_worker_e2e import env  # noqa: F401  (fixture)


def _sig(payload: bytes, secret: str, ts: int | None = None) -> str:
    ts = ts or int(time.time())
    return f"t={ts},v1=" + hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()


def test_stripe_signature():
    body = b'{"id":"evt_1"}'
    assert billing.verify_stripe_signature(body, _sig(body, "whsec"), "whsec")
    assert not billing.verify_stripe_signature(body + b" ", _sig(body, "whsec"), "whsec")
    assert not billing.verify_stripe_signature(body, _sig(body, "whsec", ts=int(time.time()) - 3600), "whsec")
    assert not billing.verify_stripe_signature(body, _sig(body, "whsec"), None)


def test_webhook_upgrades_and_cancels(database, monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec")
    monkeypatch.setenv("SECONDLOOK_SKIP_MIGRATE", "1")
    from secondlook.app import app

    def send(c, event):
        body = json.dumps(event).encode()
        return c.post("/billing/stripe", content=body, headers={"stripe-signature": _sig(body, "whsec")})

    with TestClient(app, base_url="https://testserver") as c:
        done = {"id": "evt_1", "type": "checkout.session.completed",
                "data": {"object": {"client_reference_id": "42", "customer": "cus_1", "subscription": "sub_1"}}}
        assert send(c, done).json()["result"] == "upgraded"
        assert send(c, done).json()["result"] == "duplicate"            # redelivery applied once
        assert billing.account(42)["plan"] == "team"
        assert c.post("/billing/stripe", content=b"{}", headers={"stripe-signature": "t=1,v1=00"}).status_code == 400
        cancel = {"id": "evt_2", "type": "customer.subscription.deleted", "data": {"object": {"id": "sub_1", "status": "canceled"}}}
        assert send(c, cancel).json()["result"] == "subscription canceled"
        assert billing.account(42)["plan"] == "free"


def test_quota_blocks_private_repos_only(env, database, monkeypatch):  # noqa: F811
    fake, repo = env
    monkeypatch.setenv("SECONDLOOK_PLANS", json.dumps({"free": {"private_reviews_per_month": 0}}))
    payload = {"action": "opened", "installation": {"id": 1}, "repository": {"full_name": "o/r"},
               "pull_request": {"number": 7, "head": {"sha": fake.head}, "base": {"sha": fake.base}}}
    webhooks.handle("pull_request", "q1", payload)
    worker.run_job(queue.claim())
    assert fake.reviews == []
    assert database.fetchone("SELECT status_reason FROM reviews")["status_reason"] == "plan_limit"
    assert fake.checks[-1][2]["output"]["title"] == "Monthly review limit reached"

    # Public repositories are never limited.
    base_pull = fake.pull
    fake.pull = lambda r, n: {**base_pull(r, n), "base": {"sha": fake.base, "repo": {"private": False}}}
    database.execute("DELETE FROM reviews")
    webhooks.handle("pull_request", "q2", payload)
    worker.run_job(queue.claim())
    assert len(fake.reviews) == 1


def test_checkout_requires_access(database, monkeypatch):
    monkeypatch.setenv("GITHUB_CLIENT_ID", "cid")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "cs")
    monkeypatch.setenv("SESSION_SECRET", "s" * 32)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test")
    monkeypatch.setenv("STRIPE_PRICE_TEAM", "price_1")
    monkeypatch.setenv("SECONDLOOK_SKIP_MIGRATE", "1")
    from secondlook import web_auth
    from secondlook.app import app

    monkeypatch.setattr(billing, "create_checkout", lambda inst, ok, cancel, http=None: f"https://checkout.stripe.test/{inst}")
    with TestClient(app, base_url="https://testserver") as c:
        c.cookies.set(web_auth.SESSION_COOKIE, web_auth.sign({"login": "dev", "inst": [{"id": 5, "account": "acme"}]}))
        assert c.post("/billing/checkout?installation=6", follow_redirects=False).status_code == 403
        r = c.post("/billing/checkout?installation=5", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "https://checkout.stripe.test/5"
        assert "Upgrade" in c.get("/").text
