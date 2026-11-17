"""HTTP service: webhook endpoint, health, metrics, dashboard."""
from __future__ import annotations

import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import db, stats, webhooks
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


def _auth(request: Request) -> None:
    token = get_settings().dashboard_token
    if not token:
        return
    given = request.query_params.get("token") or request.cookies.get("sl_token") or \
        request.headers.get("authorization", "").removeprefix("Bearer ")
    if not secrets.compare_digest(given or "", token):
        raise HTTPException(401, "dashboard token required (?token=...)")


@app.get("/api/stats")
async def api_stats(request: Request, days: int = 30):
    _auth(request)
    return JSONResponse(await run_in_threadpool(stats.overview, days), headers={"cache-control": "no-store"})


@app.get("/metrics", response_class=PlainTextResponse)
async def metrics(request: Request):
    _auth(request)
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
    _auth(request)
    o = await run_in_threadpool(stats.overview, days)
    recent = await run_in_threadpool(stats.recent_reviews, 50)
    bench = _bench_summary()
    resp = HTMLResponse(templates.get_template("dashboard.html").render(o=o, recent=recent, bench=bench, version=_VERSION,
                                                                         token=request.query_params.get("token", "")))
    if request.query_params.get("token"):
        resp.set_cookie("sl_token", request.query_params["token"], httponly=True, samesite="lax", secure=True)
    return resp


@app.get("/reviews/{review_id}", response_class=HTMLResponse)
async def review_page(request: Request, review_id: int):
    _auth(request)
    r = await run_in_threadpool(stats.review_detail, review_id)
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
