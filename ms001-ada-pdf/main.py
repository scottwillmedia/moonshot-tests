"""MS-001 ADA Title II PDF/UA & WCAG 2.1 AA scanner - FastAPI app (Render free tier)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from scanner import FREE_PAGE_LIMIT, MAX_UPLOAD_BYTES, ScanError, scan_pdf

BASE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE, "static")
SAMPLE = os.path.join(BASE, "samples", "sample_municipal_agenda.pdf")
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE, "data"))
EVENTS_FILE = os.path.join(DATA_DIR, "events.jsonl")
EMAILS_FILE = os.path.join(DATA_DIR, "emails.jsonl")
DEFAULT_METRICS_KEY = "ms001-metrics-2026"

EVENT_TYPES = {"page_view", "sample_run", "external_scan", "paid_intent_click", "email_capture"}
TIERS = {"batch_49": "$49 Batch Remediation Pack", "unlimited_149": "$149/mo Unlimited Municipal Plan"}
BOT_RE = re.compile(
    r"bot|crawl|spider|slurp|bingpreview|headless|phantom|curl|wget|python-requests|python-urllib|"
    r"go-http-client|httpx|aiohttp|scrapy|uptime|pingdom|monitor|render-health|kube-probe|"
    r"facebookexternalhit|preview|lighthouse|pagespeed", re.I)
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")

app = FastAPI(title="MS-001 ADA Title II PDF Checker", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

_lock = threading.Lock()
_events: list[dict] = []
_rate: dict[str, list[float]] = defaultdict(list)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load():
    os.makedirs(DATA_DIR, exist_ok=True)
    if os.path.exists(EVENTS_FILE):
        with open(EVENTS_FILE, encoding="utf-8") as fh:
            for line in fh:
                try:
                    _events.append(json.loads(line))
                except Exception:
                    pass


_load()


def client_ip(req: Request) -> str:
    xff = req.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return req.client.host if req.client else "unknown"


def visitor_id(req: Request) -> str:
    salt = os.environ.get("VISITOR_SALT", "ms001")
    raw = f"{salt}|{client_ip(req)}|{req.headers.get('user-agent', '')}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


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


def log_event(req: Request, etype: str, **props) -> dict | None:
    """Append a structured event (JSONL on disk + memory). Bots are not counted."""
    assert etype in EVENT_TYPES
    if is_bot(req):
        return None
    ev = {"ts": _now(), "event": etype, "visitor": visitor_id(req),
          "path": req.url.path, "referrer": (req.headers.get("referer") or "")[:300],
          "utm_source": (req.query_params.get("utm_source") or props.pop("utm_source", "") or "")[:80],
          **props}
    with _lock:
        _events.append(ev)
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(EVENTS_FILE, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(ev) + "\n")
        except OSError:
            pass
    return ev


def _scan_props(report: dict) -> dict:
    return {"file_sha256": report["file"]["sha256"], "file_bytes": report["file"]["bytes"],
            "pages_total": report["pages"]["total"], "verdict": report["summary"]["verdict"],
            "score": report["summary"]["score"], "failed": report["summary"]["failed"]}


# ------------------------------------------------------------------ pages
@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    log_event(request, "page_view")
    with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as fh:
        return HTMLResponse(fh.read())


@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": "ms001-ada-pdf", "time": _now()}


@app.get("/sample.pdf")
def sample_pdf():
    return FileResponse(SAMPLE, media_type="application/pdf", filename="sample_municipal_agenda.pdf")


# ------------------------------------------------------------------ scanning
async def _read_upload(file: UploadFile) -> bytes:
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File is larger than the 15 MB limit for the free checker.")
    return data


@app.post("/api/scan")
async def api_scan(request: Request, file: UploadFile = File(...)):
    if not rate_ok(request, "scan"):
        raise HTTPException(429, "Too many scans from this connection. Please wait a minute.")
    data = await _read_upload(file)
    name = os.path.basename(file.filename or "upload.pdf")[:120]
    try:
        report = scan_pdf(data, name, FREE_PAGE_LIMIT)
    except ScanError as e:
        raise HTTPException(400, str(e))
    report["source"] = "upload"
    log_event(request, "external_scan", **_scan_props(report))
    return JSONResponse(report)


@app.post("/api/scan-sample")
def api_scan_sample(request: Request):
    if not rate_ok(request, "scan"):
        raise HTTPException(429, "Too many scans from this connection. Please wait a minute.")
    with open(SAMPLE, "rb") as fh:
        report = scan_pdf(fh.read(), "sample_municipal_agenda.pdf", FREE_PAGE_LIMIT)
    report["source"] = "sample"
    log_event(request, "sample_run", **_scan_props(report))
    return JSONResponse(report)


# ------------------------------------------------------------------ intent + email
async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else {}
    except Exception:
        return {}


@app.post("/api/intent")
async def api_intent(request: Request):
    body = await _json_body(request)
    tier = str(body.get("tier", ""))
    if tier not in TIERS:
        raise HTTPException(400, "Unknown tier.")
    if not rate_ok(request, "intent", 60):
        raise HTTPException(429, "Too many requests.")
    log_event(request, "paid_intent_click", tier=tier, tier_label=TIERS[tier],
              utm_source=str(body.get("utm_source", ""))[:80])
    return {"ok": True, "tier": tier, "label": TIERS[tier]}


@app.post("/api/email")
async def api_email(request: Request):
    body = await _json_body(request)
    email = str(body.get("email", "")).strip().lower()
    tier = str(body.get("tier", "")) or "unspecified"
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise HTTPException(400, "Please enter a valid email address.")
    if tier not in TIERS and tier != "unspecified":
        tier = "unspecified"
    if not rate_ok(request, "email", 10):
        raise HTTPException(429, "Too many requests.")
    org_type = str(body.get("org_type", ""))[:60]
    ev = log_event(request, "email_capture", tier=tier, org_type=org_type,
                   email_hash=hashlib.sha256(email.encode()).hexdigest()[:16])
    if ev is not None:  # store the address itself separately (needed to contact early-access signups)
        with _lock:
            try:
                with open(EMAILS_FILE, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"ts": ev["ts"], "email": email, "tier": tier,
                                         "org_type": org_type, "visitor": ev["visitor"]}) + "\n")
            except OSError:
                pass
    return {"ok": True}


# ------------------------------------------------------------------ metrics
def _metrics_key() -> str:
    return os.environ.get("METRICS_KEY") or DEFAULT_METRICS_KEY


@app.get("/api/metrics")
def api_metrics(request: Request, key: str = "", include_emails: int = 0):
    if not hmac.compare_digest(key, _metrics_key()):
        raise HTTPException(403, "Forbidden")
    with _lock:
        evs = list(_events)
    counts = Counter(e["event"] for e in evs)
    uniq = {t: len({e["visitor"] for e in evs if e["event"] == t}) for t in EVENT_TYPES}
    ext = [e for e in evs if e["event"] == "external_scan"]
    intent = [e for e in evs if e["event"] == "paid_intent_click"]
    out = {
        "generated_at": _now(),
        "counts": {t: counts.get(t, 0) for t in sorted(EVENT_TYPES)},
        "unique_visitors": {t: uniq[t] for t in sorted(EVENT_TYPES)},
        "demand_test": {
            "external_scans_total": len(ext),
            "unique_external_pdfs": len({e.get("file_sha256") for e in ext}),
            "unique_external_scanners": len({e["visitor"] for e in ext}),
            "paid_intent_clicks_total": len(intent),
            "unique_paid_intent_clickers": len({e["visitor"] for e in intent}),
            "paid_intent_by_tier": dict(Counter(e.get("tier") for e in intent)),
            "email_captures": counts.get("email_capture", 0),
            "pass_criteria": ">=15 unique external PDFs scanned AND >=3 users clicking $49/$149 intent within 48h",
            "kill_criteria": "<10 external PDF uploads OR 0 paid-intent clicks within 48h",
        },
        "first_event": evs[0]["ts"] if evs else None,
        "last_event": evs[-1]["ts"] if evs else None,
        "storage": "JSONL on local disk (ephemeral on Render free tier - export regularly)",
        "recent_events": evs[-50:],
    }
    if include_emails and os.path.exists(EMAILS_FILE):
        with open(EMAILS_FILE, encoding="utf-8") as fh:
            out["emails"] = [json.loads(l) for l in fh if l.strip()]
    return out
