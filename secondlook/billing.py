"""Plans, quotas and Stripe billing for hosted mode.

Inactive unless configured: with no STRIPE_SECRET_KEY every installation is on the
default plan and quotas still apply (set SECONDLOOK_PLANS to change them).

  SECONDLOOK_PLANS        JSON overriding PLANS below, e.g. {"free": {"private_reviews_per_month": 50}}
  STRIPE_SECRET_KEY       enables checkout
  STRIPE_PRICE_TEAM       Stripe price id for the team plan
  STRIPE_WEBHOOK_SECRET   verifies /billing/stripe deliveries
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time

import httpx

from . import db

PLANS: dict[str, dict] = {
    # private_reviews_per_month: None = unlimited. Public repositories are never limited.
    "free": {"label": "Free", "private_reviews_per_month": 100},
    "team": {"label": "Team", "private_reviews_per_month": None},
    "enterprise": {"label": "Enterprise", "private_reviews_per_month": None},
}


def plans() -> dict[str, dict]:
    out = {k: dict(v) for k, v in PLANS.items()}
    try:
        for k, v in json.loads(os.environ.get("SECONDLOOK_PLANS") or "{}").items():
            out.setdefault(k, {"label": k.title()}).update(v)
    except ValueError:
        pass
    return out


def account(installation_id: int) -> dict:
    row = db.fetchone("SELECT * FROM accounts WHERE installation_id=%s", (installation_id,))
    return row or {"installation_id": installation_id, "plan": "free", "status": "active"}


def usage_this_month(installation_id: int) -> int:
    return db.fetchone(
        """SELECT count(*) AS n FROM reviews WHERE installation_id=%s AND status IN ('completed','running')
           AND private IS NOT FALSE AND queued_at >= date_trunc('month', now())""",
        (installation_id,))["n"]


def quota_check(installation_id: int, private_repo: bool) -> tuple[bool, str]:
    """(allowed, reason). Public repositories are always allowed."""
    if not private_repo:
        return True, ""
    acct = account(installation_id)
    plan = plans().get(acct["plan"]) or plans()["free"]
    if acct.get("status") == "canceled":
        plan = plans()["free"]
    limit = plan.get("private_reviews_per_month")
    if limit is None:
        return True, ""
    used = usage_this_month(installation_id)
    if used >= limit:
        return False, f"{plan['label']} plan limit reached: {used} of {limit} private-repository reviews this month"
    return True, ""


# ---------------------------------------------------------------- Stripe
def stripe_enabled() -> bool:
    return bool(os.environ.get("STRIPE_SECRET_KEY") and os.environ.get("STRIPE_PRICE_TEAM"))


def create_checkout(installation_id: int, success_url: str, cancel_url: str, http: httpx.Client | None = None) -> str:
    http = http or httpx.Client(timeout=30)
    r = http.post("https://api.stripe.com/v1/checkout/sessions",
                  auth=(os.environ["STRIPE_SECRET_KEY"], ""),
                  data={"mode": "subscription", "line_items[0][price]": os.environ["STRIPE_PRICE_TEAM"],
                        "line_items[0][quantity]": "1", "client_reference_id": str(installation_id),
                        "metadata[installation_id]": str(installation_id),
                        "subscription_data[metadata][installation_id]": str(installation_id),
                        "success_url": success_url, "cancel_url": cancel_url})
    r.raise_for_status()
    return r.json()["url"]


def verify_stripe_signature(payload: bytes, header: str | None, secret: str | None, tolerance: int = 300,
                            now: float | None = None) -> bool:
    """Stripe scheme: header 't=<ts>,v1=<hex>'; signature = HMAC-SHA256(secret, f'{t}.{payload}')."""
    if not (header and secret):
        return False
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    sigs = [v for k, v in (p.split("=", 1) for p in header.split(",") if "=" in p) if k == "v1"]
    try:
        ts = int(parts.get("t", ""))
    except ValueError:
        return False
    if abs((now or time.time()) - ts) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, s) for s in sigs)


def apply_event(event: dict) -> str:
    """Update accounts from a verified Stripe event. Idempotent per event id."""
    with db.tx() as c:
        if c.execute("INSERT INTO stripe_events (id, type) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING id",
                     (event["id"], event["type"])).fetchone() is None:
            return "duplicate"
        obj = (event.get("data") or {}).get("object") or {}
        inst = (obj.get("metadata") or {}).get("installation_id") or obj.get("client_reference_id")
        if event["type"] == "checkout.session.completed" and inst:
            c.execute("""INSERT INTO accounts (installation_id, plan, status, stripe_customer_id, stripe_subscription_id)
                         VALUES (%s, 'team', 'active', %s, %s)
                         ON CONFLICT (installation_id) DO UPDATE SET plan='team', status='active',
                           stripe_customer_id=EXCLUDED.stripe_customer_id,
                           stripe_subscription_id=EXCLUDED.stripe_subscription_id, updated_at=now()""",
                      (int(inst), obj.get("customer"), obj.get("subscription")))
            return "upgraded"
        if event["type"] in ("customer.subscription.updated", "customer.subscription.deleted"):
            status = "canceled" if event["type"].endswith("deleted") else {
                "active": "active", "trialing": "active", "past_due": "past_due"}.get(obj.get("status"), "canceled")
            n = c.execute("UPDATE accounts SET status=%s, plan=CASE WHEN %s='canceled' THEN 'free' ELSE plan END, "
                          "updated_at=now() WHERE stripe_subscription_id=%s", (status, status, obj.get("id"))).rowcount
            return f"subscription {status}" if n else "unknown subscription"
    return "ignored"
