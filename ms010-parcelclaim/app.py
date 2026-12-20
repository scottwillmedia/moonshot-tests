"""MS-010 ParcelClaim - flat-fee FedEx/UPS refund finder (Render free tier demand test)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timezone

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.formparsers import MultiPartParser

from audit import CsvError, audit_csv
from sample_data import sample_csv_bytes

BASE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE, "static")
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE, "data"))
DB_PATH = os.path.join(DATA_DIR, "metrics.sqlite3")
DEFAULT_METRICS_KEY = "ms010-metrics-2026"
DEFAULT_BASE_URL = "https://parcelclaim-audit.onrender.com"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024

# Keep multipart uploads in memory (never spooled to a temp file on disk).
MultiPartParser.spool_max_size = MAX_UPLOAD_BYTES + 1024 * 1024

TIERS = {"audit_19": "$19 one-off invoice audit", "monthly_29": "$29/mo (up to 500 shipments)",
         "monthly_49": "$49/mo (up to 2,000 shipments)"}
CLIENT_EVENTS = {"copy_claim_click", "paid_intent_click", "sample_download"}
EVENT_TYPES = ["page_view", "csv_upload", "sample_run", "copy_claim_click", "paid_intent_click",
               "email_capture", "sample_download", "upload_error"]

BOT_RE = re.compile(
    r"bot|crawl|spider|slurp|bingpreview|headless|phantom|curl|wget|python-requests|python-urllib|"
    r"go-http-client|httpx|aiohttp|scrapy|uptime|pingdom|monitor|render-health|kube-probe|"
    r"facebookexternalhit|preview|lighthouse|pagespeed", re.I)
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")

app = FastAPI(title="ParcelClaim", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

_lock = threading.Lock()
_rate: dict[str, list[float]] = defaultdict(list)


def base_url() -> str:
    return (os.environ.get("PUBLIC_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _as_of() -> date:
    v = os.environ.get("AS_OF_DATE")
    return date.fromisoformat(v) if v else date.today()


def db() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("""CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, event TEXT NOT NULL, visitor TEXT,
        path TEXT, referrer TEXT, utm_source TEXT, props TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS emails (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, email TEXT NOT NULL, tier TEXT,
        shipments_per_month TEXT, visitor TEXT, UNIQUE(email, tier))""")
    return conn


def client_ip(req: Request) -> str:
    xff = req.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return req.client.host if req.client else "unknown"


def visitor_id(req: Request) -> str:
    salt = os.environ.get("VISITOR_SALT", "ms010")
    return hashlib.sha256(f"{salt}|{client_ip(req)}|{req.headers.get('user-agent', '')}".encode()).hexdigest()[:16]


def is_bot(req: Request) -> bool:
    ua = req.headers.get("user-agent", "")
    return (not ua) or bool(BOT_RE.search(ua))


def rate_ok(req: Request, bucket: str, limit: int = 30, window: float = 60.0) -> bool:
    key = f"{bucket}|{client_ip(req)}"
    now = time.time()
    with _lock:
        hits = [t for t in _rate[key] if now - t < window]
        if len(hits) >= limit:
            _rate[key] = hits
            return False
        hits.append(now)
        _rate[key] = hits
    return True


def log_event(req: Request, etype: str, **props) -> bool:
    assert etype in EVENT_TYPES, etype
    if is_bot(req):
        return False
    utm = (req.query_params.get("utm_source") or props.pop("utm_source", "") or "")[:80]
    with _lock:
        conn = db()
        try:
            conn.execute("INSERT INTO events (ts, event, visitor, path, referrer, utm_source, props) VALUES (?,?,?,?,?,?,?)",
                         (_now(), etype, visitor_id(req), req.url.path, (req.headers.get("referer") or "")[:300],
                          utm, json.dumps(props)))
            conn.commit()
        finally:
            conn.close()
    return True


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else {}
    except Exception:
        return {}


# ------------------------------------------------------------------ pages
@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    log_event(request, "page_view")
    with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as fh:
        html = fh.read()
    return HTMLResponse(html.replace("{{BASE_URL}}", base_url()))


@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": "ms010-parcelclaim", "time": _now()}


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    return f"User-agent: *\nAllow: /\nDisallow: /api/\n\nSitemap: {base_url()}/sitemap.xml\n"


@app.get("/sitemap.xml")
def sitemap():
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
           f"  <url><loc>{base_url()}/</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>\n"
           f"  <url><loc>{base_url()}/sample.csv</loc><changefreq>monthly</changefreq><priority>0.3</priority></url>\n"
           "</urlset>\n")
    return Response(xml, media_type="application/xml")


@app.get("/sample.csv")
def sample_csv(request: Request):
    log_event(request, "sample_download")
    return Response(sample_csv_bytes(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="parcelclaim_sample_dec_2026.csv"'})


# ------------------------------------------------------------------ audit
def _summary_props(rep: dict) -> dict:
    return {"shipments": rep["shipments"], "rows": rep["rows"], "carriers": rep["carriers"],
            "recoverable_total": rep["recoverable_total"],
            "claimable_items": len(rep["items"]),
            "late_claimable": rep["categories"]["late_guaranteed"]["count"]}


@app.post("/api/audit")
async def api_audit(request: Request, file: UploadFile = File(...)):
    if not rate_ok(request, "audit"):
        raise HTTPException(429, "Too many uploads from this connection. Please wait a minute.")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File is larger than the 10 MB limit.")
    name = (file.filename or "").lower()
    if name.endswith((".pdf", ".xlsx", ".xls")):
        log_event(request, "upload_error", reason="unsupported_format", ext=os.path.splitext(name)[1])
        raise HTTPException(400, "Please upload a CSV export of your invoice (PDF and Excel files aren't supported yet). "
                                 "In FedEx Billing Online or UPS Billing Center choose the CSV billing data download.")
    try:
        rep = audit_csv(data, _as_of(), "upload")
    except CsvError as e:
        log_event(request, "upload_error", reason="parse_error")
        raise HTTPException(400, str(e))
    except Exception:
        log_event(request, "upload_error", reason="unexpected")
        raise HTTPException(400, "We couldn't read this CSV. Please check it is a FedEx or UPS billing export.")
    finally:
        del data  # CSV bytes are discarded; nothing is written to disk
    log_event(request, "csv_upload", **_summary_props(rep))
    return JSONResponse(rep)


@app.post("/api/audit-sample")
def api_audit_sample(request: Request):
    if not rate_ok(request, "audit"):
        raise HTTPException(429, "Too many requests. Please wait a minute.")
    rep = audit_csv(sample_csv_bytes(), _as_of(), "sample")
    log_event(request, "sample_run", **_summary_props(rep))
    return JSONResponse(rep)


# ------------------------------------------------------------------ telemetry + waitlist
@app.post("/api/event")
async def api_event(request: Request):
    body = await _json_body(request)
    ev = str(body.get("event", ""))
    if ev not in CLIENT_EVENTS:
        raise HTTPException(400, "Unknown event.")
    if not rate_ok(request, "event", 60):
        raise HTTPException(429, "Too many requests.")
    props = {"utm_source": str(body.get("utm_source", ""))[:80]}
    if ev == "paid_intent_click":
        tier = str(body.get("tier", ""))
        if tier not in TIERS:
            raise HTTPException(400, "Unknown tier.")
        props.update(tier=tier, tier_label=TIERS[tier])
    if ev == "copy_claim_click":
        props["carrier"] = str(body.get("carrier", ""))[:20]
        props["source"] = str(body.get("source", ""))[:20]
    log_event(request, ev, **props)
    return {"ok": True}


@app.post("/api/waitlist")
async def api_waitlist(request: Request):
    body = await _json_body(request)
    email = str(body.get("email", "")).strip().lower()
    tier = str(body.get("tier", "")) or "audit_19"
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise HTTPException(400, "Please enter a valid email address.")
    if tier not in TIERS:
        tier = "audit_19"
    if not rate_ok(request, "email", 10):
        raise HTTPException(429, "Too many requests.")
    spm = str(body.get("shipments_per_month", ""))[:20]
    logged = log_event(request, "email_capture", tier=tier,
                       email_hash=hashlib.sha256(email.encode()).hexdigest()[:16])
    if logged:
        with _lock:
            conn = db()
            try:
                conn.execute("INSERT OR IGNORE INTO emails (ts, email, tier, shipments_per_month, visitor) VALUES (?,?,?,?,?)",
                             (_now(), email, tier, spm, visitor_id(request)))
                conn.commit()
            finally:
                conn.close()
    return {"ok": True, "message": "You're on the early-access list. We'll email you when paid audits open. No charge today."}


def _metrics_key() -> str:
    return os.environ.get("METRICS_KEY") or DEFAULT_METRICS_KEY


@app.get("/api/metrics")
def api_metrics(request: Request, key: str = "", include_emails: int = 0):
    if not hmac.compare_digest(key, _metrics_key()):
        raise HTTPException(403, "Forbidden")
    with _lock:
        conn = db()
        try:
            rows = conn.execute("SELECT ts, event, visitor, path, referrer, utm_source, props FROM events ORDER BY id").fetchall()
            emails = conn.execute("SELECT ts, email, tier, shipments_per_month FROM emails ORDER BY id").fetchall()
        finally:
            conn.close()
    evs = [{"ts": r[0], "event": r[1], "visitor": r[2], "path": r[3], "referrer": r[4], "utm_source": r[5],
            **json.loads(r[6] or "{}")} for r in rows]
    counts = {t: 0 for t in EVENT_TYPES}
    uniq = {t: set() for t in EVENT_TYPES}
    for e in evs:
        counts[e["event"]] = counts.get(e["event"], 0) + 1
        uniq.setdefault(e["event"], set()).add(e["visitor"])
    uploads = [e for e in evs if e["event"] == "csv_upload"]
    intents = [e for e in evs if e["event"] == "paid_intent_click"]
    by_tier = {t: sum(1 for e in intents if e.get("tier") == t) for t in TIERS}
    rec = sorted(e.get("recoverable_total", 0.0) for e in uploads)
    median_rec = None
    if rec:
        mid = len(rec) // 2
        median_rec = rec[mid] if len(rec) % 2 else round((rec[mid - 1] + rec[mid]) / 2, 2)
    refs: dict[str, int] = defaultdict(int)
    for e in evs:
        if e["event"] == "page_view":
            refs[e.get("utm_source") or e.get("referrer") or "(direct)"] += 1
    out = {
        "generated_at": _now(),
        "counts": counts,
        "unique_visitors": {t: len(v) for t, v in uniq.items()},
        "demand_test": {
            "external_csv_uploads_total": len(uploads),
            "unique_uploaders": len({e["visitor"] for e in uploads}),
            "sample_runs": counts["sample_run"],
            "copy_claim_clicks": counts["copy_claim_click"],
            "paid_intent_clicks_total": len(intents),
            "unique_paid_intent_clickers": len({e["visitor"] for e in intents}),
            "paid_intent_by_tier": by_tier,
            "email_captures": len(emails),
            "median_recoverable_per_upload": median_rec,
            "uploads_with_zero_recoverable": sum(1 for x in rec if x <= 0),
            "pass_criteria": ">=25 external invoice uploads AND >=5 paid-intent clicks within 48h",
            "kill_criteria": "<8 external uploads OR 0 paid-intent clicks within 48h; or median claimable < $20 per invoice across first 25 uploads",
        },
        "page_views_by_source": dict(refs),
        "first_event": evs[0]["ts"] if evs else None,
        "last_event": evs[-1]["ts"] if evs else None,
        "storage": "SQLite telemetry in DATA_DIR (ephemeral on Render free tier - export regularly). Uploaded CSVs are never stored.",
        "recent_events": evs[-50:],
    }
    if include_emails:
        out["emails"] = [{"ts": r[0], "email": r[1], "tier": r[2], "shipments_per_month": r[3]} for r in emails]
    return out

