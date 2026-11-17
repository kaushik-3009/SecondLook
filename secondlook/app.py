"""HTTP service: webhook endpoint, health, metrics, dashboard."""
from __future__ import annotations

import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

import httpx

from . import billing, db, stats, web_auth, webhooks
from .config import get_settings

log = logging.getLogger("secondlook.app")
templates = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"),
                        autoescape=select_autoescape(["html"]))


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if os.environ.get("SECONDLOOK_SKIP_MIGRATE") != "1":
        await run_in_threadpool(db.migrate)
    yield
    db.close_pool()


from . import __version__ as _VERSION  # noqa: E402

app = FastAPI(title="Second Look", version=_VERSION, lifespan=lifespan)


@app.post("/webhooks/github")
async def github_webhook(request: Request):
    body = await request.body()
    s = get_settings()
    if not webhooks.verify_signature(s.webhook_secret, body, request.headers.get("x-hub-signature-256")):
        raise HTTPException(401, "bad signature")
    delivery = request.headers.get("x-github-delivery")
    event = request.headers.get("x-github-event")
    if not delivery or not event:
        raise HTTPException(400, "missing delivery headers")
    try:
        payload = webhooks.parse_body(body)
    except ValueError:
        raise HTTPException(400, "invalid json")
    out = await run_in_threadpool(webhooks.handle, event, delivery, payload)
    log.info("delivery %s %s.%s -> %s %s", delivery, event, payload.get("action"), out.status, out.detail)
    return JSONResponse({"status": out.status, "detail": out.detail, "job_id": out.job_id}, status_code=202)


@app.get("/version")
async def version():
    return {"version": _VERSION, "commit": os.environ.get("GIT_SHA", "")}


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    try:
        await run_in_threadpool(db.fetchone, "SELECT 1 AS ok")
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)}, status_code=503)
    return {"ok": True}


def _viewer(request: Request, *, admin: bool = False) -> web_auth.Viewer:
    v = web_auth.viewer(request, get_settings().dashboard_token)
    if v is None or (admin and v.kind not in ("admin", "open")):
        raise HTTPException(401, "sign in at /login, or pass the dashboard token")
    return v


def _redirect_uri(request: Request) -> str:
    base = get_settings().public_url or str(request.base_url).rstrip("/")
    return f"{base.rstrip('/')}/oauth/callback"


@app.get("/login")
async def login(request: Request):
    if not web_auth.oauth_configured():
        raise HTTPException(404, "GitHub sign-in is not configured (GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET, SESSION_SECRET)")
    url, state = web_auth.authorize_url(_redirect_uri(request))
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(web_auth.STATE_COOKIE, state, max_age=600, httponly=True, samesite="lax", secure=True)
    return resp


@app.get("/oauth/callback")
async def oauth_callback(request: Request, code: str = "", state: str = ""):
    expected = web_auth.unsign(request.cookies.get(web_auth.STATE_COOKIE))
    if not code or not expected or not secrets.compare_digest(state, expected.get("state", "")):
        raise HTTPException(400, "sign-in expired or was tampered with; start again at /login")
    try:
        token = await run_in_threadpool(web_auth.exchange_code, code, _redirect_uri(request))
        ident = await run_in_threadpool(web_auth.load_identity, token)
    except (PermissionError, httpx.HTTPError, KeyError) as e:
        raise HTTPException(502, f"GitHub sign-in failed: {e}")
    resp = RedirectResponse("/", status_code=302)
    resp.set_cookie(web_auth.SESSION_COOKIE, web_auth.sign(ident), max_age=web_auth.SESSION_TTL,
                    httponly=True, samesite="lax", secure=True)
    resp.delete_cookie(web_auth.STATE_COOKIE)
    return resp


@app.get("/logout")
async def logout():
    resp = RedirectResponse("/", status_code=302)
    resp.delete_cookie(web_auth.SESSION_COOKIE)
    resp.delete_cookie("sl_token")
    return resp


@app.post("/billing/checkout")
async def billing_checkout(request: Request, installation: int):
    v = _viewer(request)
    if v.scope is not None and installation not in v.scope:
        raise HTTPException(403, "you don't have access to that installation")
    if not billing.stripe_enabled():
        raise HTTPException(404, "billing is not enabled")
    base = get_settings().public_url or str(request.base_url).rstrip("/")
    url = await run_in_threadpool(billing.create_checkout, installation, f"{base}/?upgraded=1", f"{base}/")
    return RedirectResponse(url, status_code=303)


@app.post("/billing/stripe")
async def stripe_webhook(request: Request):
    body = await request.body()
    if not billing.verify_stripe_signature(body, request.headers.get("stripe-signature"),
                                           os.environ.get("STRIPE_WEBHOOK_SECRET")):
        raise HTTPException(400, "bad signature")
    import json as _json

    result = await run_in_threadpool(billing.apply_event, _json.loads(body))
    return {"result": result}


@app.get("/api/stats")
async def api_stats(request: Request, days: int = 30):
    v = _viewer(request)
    return JSONResponse(await run_in_threadpool(stats.overview, days, v.scope), headers={"cache-control": "no-store"})


@app.get("/metrics", response_class=PlainTextResponse)
async def metrics(request: Request):
    _viewer(request, admin=True)
    o = await run_in_threadpool(stats.overview, 1)
    q = o["queue"]
    lines = [f'secondlook_jobs{{status="{k}"}} {v}' for k, v in q.items() if k != "oldest_queued_seconds"]
    lines.append(f"secondlook_queue_oldest_seconds {q['oldest_queued_seconds']}")
    for k, v in o["reviews"].items():
        lines.append(f'secondlook_reviews_24h{{status="{k}"}} {v or 0}')
    if o["latency_ms"]["p95"] is not None:
        lines.append(f"secondlook_latency_p95_ms {o['latency_ms']['p95']}")
    return "\n".join(lines) + "\n"


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, days: int = 30):
    v = web_auth.viewer(request, get_settings().dashboard_token)
    if v is None:
        if web_auth.oauth_configured():
            return RedirectResponse("/login", status_code=302)
        raise HTTPException(401, "dashboard token required (?token=...)")
    s = get_settings()
    if v.kind == "user" and not v.installations:
        return HTMLResponse(templates.get_template("onboarding.html").render(
            v=v, install_url=f"https://github.com/apps/{s.app_slug}/installations/new", version=_VERSION))
    o = await run_in_threadpool(stats.overview, days, v.scope)
    recent = await run_in_threadpool(stats.recent_reviews, 50, v.scope)
    bench = _bench_summary() if v.kind != "user" else None
    first_run = v.kind == "user" and not recent
    accounts = []
    if v.kind == "user":
        for i in v.installations or []:
            acct = await run_in_threadpool(billing.account, i["id"])
            plan = billing.plans().get(acct["plan"], {})
            accounts.append({"id": i["id"], "account": i["account"], "plan": plan.get("label", acct["plan"]),
                             "limit": plan.get("private_reviews_per_month"),
                             "used": await run_in_threadpool(billing.usage_this_month, i["id"]),
                             "can_upgrade": billing.stripe_enabled() and acct["plan"] == "free"})
    resp = HTMLResponse(templates.get_template("dashboard.html").render(
        o=o, recent=recent, bench=bench, version=_VERSION, v=v, first_run=first_run, accounts=accounts,
        install_url=f"https://github.com/apps/{s.app_slug}/installations/new",
        token=request.query_params.get("token", "")))
    if request.query_params.get("token") and v.kind == "admin":
        resp.set_cookie("sl_token", request.query_params["token"], httponly=True, samesite="lax", secure=True)
    return resp


@app.get("/reviews/{review_id}", response_class=HTMLResponse)
async def review_page(request: Request, review_id: int):
    v = _viewer(request)
    r = await run_in_threadpool(stats.review_detail, review_id, v.scope)
    if not r:
        raise HTTPException(404)
    return templates.get_template("review.html").render(r=r)


def _bench_summary() -> dict | None:
    import json

    p = Path(__file__).resolve().parent.parent / "bench" / "results" / "summary.json"
    if p.exists():
        try:
            return json.loads(p.read_text())
        except ValueError:
            return None
    return None
