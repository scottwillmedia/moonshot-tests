"""MS-003 web service: Stripe/Shopify -> EN 16931 / XRechnung 3.0 validator + 1-cent VAT fixer."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import engine

APP_DIR = Path(__file__).resolve().parent
BASE = APP_DIR.parent
SAMPLES = {
    "stripe_broken": BASE / "samples/stripe_broken_1cent.json",
    "shopify_de_b2b": BASE / "samples/shopify_de_b2b_order.json",
    "xrechnung_sample": BASE / "samples/xrechnung_3_sample.xml",
}
DATA_DIR = Path(os.environ.get("MS003_DATA_DIR", str(BASE / "data")))
EVENTS_FILE = DATA_DIR / "events.jsonl"
EMAILS_FILE = DATA_DIR / "emails.jsonl"
DEFAULT_METRICS_KEY = "ms003-metrics-2026"
COUNTER_KEYS = ["page_view", "sample_run", "external_scan", "paid_intent_click", "email_capture"]

app = FastAPI(title="MS-003 XRechnung validator", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")

_lock = threading.Lock()
_counters: dict = {}
_tiers: dict = {}
_started = datetime.now(timezone.utc).isoformat()


def _reset_counters():
    _counters.clear()
    _counters.update({k: 0 for k in COUNTER_KEYS})
    _tiers.clear()
    _tiers.update({"starter": 0, "scale": 0})


_reset_counters()


def _hash(value: str) -> str:
    salt = os.environ.get("METRICS_KEY", DEFAULT_METRICS_KEY)
    return hashlib.sha256((salt + "|" + value).encode()).hexdigest()[:16]


def log_event(event: str, request: Request | None = None, **props):
    rec = {"ts": datetime.now(timezone.utc).isoformat(), "event": event, **props}
    if request is not None:
        ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "").split(",")[0].strip()
        rec["visitor"] = _hash(ip + "|" + request.headers.get("user-agent", ""))
        ref = request.headers.get("referer", "")
        if ref:
            rec["referer"] = ref[:200]
    with _lock:
        if event in _counters:
            _counters[event] += 1
        if event == "paid_intent_click" and props.get("tier") in _tiers:
            _tiers[props["tier"]] += 1
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            with EVENTS_FILE.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass


@app.middleware("http")
async def count_views(request: Request, call_next):
    response = await call_next(request)
    if request.method == "GET" and request.url.path == "/" and response.status_code == 200:
        log_event("page_view", request)
    return response


@app.get("/")
def index():
    return FileResponse(str(APP_DIR / "static/index.html"))


@app.get("/healthz", response_class=PlainTextResponse)
def healthz():
    return PlainTextResponse("OK", status_code=200)


@app.get("/api/sample/{name}")
def sample(name: str):
    p = SAMPLES.get(name)
    if not p:
        raise HTTPException(404, "Unknown sample")
    media = "application/xml" if p.suffix == ".xml" else "application/json"
    return FileResponse(str(p), media_type=media)


class ValidateIn(BaseModel):
    content: str
    sample: str | None = None


@app.post("/api/validate")
def validate(body: ValidateIn, request: Request):
    is_sample = body.sample in SAMPLES
    try:
        result = engine.process(body.content)
    except engine.InputError as e:
        log_event("invalid_input", request, sample=is_sample, error=str(e)[:200])
        raise HTTPException(400, str(e))
    except Exception as e:  # defensive: never 500 on odd input
        log_event("invalid_input", request, sample=is_sample, error=type(e).__name__)
        raise HTTPException(400, f"Could not process input ({type(e).__name__}).")
    log_event("sample_run" if is_sample else "external_scan", request,
              sample=body.sample if is_sample else None, format=result["format"],
              before_valid=result["before"]["valid"], after_valid=result["after"]["valid"],
              one_cent_drift=result["rounding"]["one_cent_drift"],
              before_errors=result["before"]["counts"].get("errors", 0))
    return JSONResponse(result)


class IntentIn(BaseModel):
    tier: str


@app.post("/api/intent")
def intent(body: IntentIn, request: Request):
    tier = body.tier.lower().strip()
    if tier not in ("starter", "scale"):
        raise HTTPException(400, "tier must be 'starter' or 'scale'")
    log_event("paid_intent_click", request, tier=tier, price_usd=49 if tier == "starter" else 149)
    return {"ok": True, "tier": tier}


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")


class EmailIn(BaseModel):
    email: str
    tier: str | None = None


@app.post("/api/email")
def email(body: EmailIn, request: Request):
    addr = body.email.strip().lower()
    if len(addr) > 254 or not EMAIL_RE.match(addr):
        raise HTTPException(400, "Please enter a valid email address.")
    tier = (body.tier or "").lower() or None
    log_event("email_capture", request, tier=tier, email_hash=_hash(addr))
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with EMAILS_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "email": addr, "tier": tier}) + "\n")
    return {"ok": True}


def _check_key(key: str | None):
    expected = os.environ.get("METRICS_KEY", DEFAULT_METRICS_KEY)
    if not key or key != expected:
        raise HTTPException(403, "Invalid metrics key")


@app.get("/api/metrics")
def metrics(key: str | None = None, include_emails: bool = False):
    _check_key(key)
    with _lock:
        counters = dict(_counters)
        tiers = dict(_tiers)
    by_format: dict = {}
    persisted = 0
    if EVENTS_FILE.exists():
        for line in EVENTS_FILE.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            persisted += 1
            if rec.get("event") in ("external_scan", "sample_run"):
                k = f"{rec['event']}:{rec.get('format')}"
                by_format[k] = by_format.get(k, 0) + 1
    emails = []
    if EMAILS_FILE.exists():
        emails = [json.loads(l) for l in EMAILS_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    ext = counters["external_scan"]
    intent = counters["paid_intent_click"]
    out = {
        "started_at": _started,
        "counters": counters,
        "paid_intent_by_tier": tiers,
        "scans_by_event_and_format_persisted": by_format,
        "persisted_events": persisted,
        "email_captures_stored": len(emails),
        "demand_test": {
            "window": "48 hours",
            "pass": ">=25 real invoice JSON/XML validations AND >=5 clicks on the $49/mo webhook automation button",
            "kill": "<15 validations OR <3 paid-intent clicks",
            "external_scan": ext,
            "paid_intent_click": intent,
            "note": "Counters are in-memory since the last restart; JSONL on Render free tier is ephemeral. Scrape regularly.",
        },
    }
    if include_emails:
        out["emails"] = emails
    return out
