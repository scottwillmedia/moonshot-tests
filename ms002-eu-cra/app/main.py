"""MS-002 EU CRA GitHub Repo Readiness Scanner - Render free-tier web service."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from .scanner import SAMPLE_REPO, ScanError, scan

BASE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", str(BASE.parent / "data")))
EVENTS_FILE = DATA_DIR / "events.jsonl"
DEFAULT_METRICS_KEY = "ms002-metrics-2026"
TRACKED = ("page_view", "sample_run", "external_scan", "scan_error", "paid_intent_click", "email_capture")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")

app = FastAPI(title="EU CRA GitHub Repo Readiness Scanner", docs_url=None, redoc_url=None, openapi_url=None)


# ---------------------------------------------------------------- telemetry
class Telemetry:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.counters: Counter = Counter()
        self.unique: dict[str, set] = defaultdict(set)
        self.tiers: Counter = Counter()
        self.first_event: str | None = None
        self.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._load()

    def _load(self) -> None:
        """Rebuild counters from JSONL if the file survived a restart (disk permitting)."""
        try:
            if EVENTS_FILE.exists():
                for line in EVENTS_FILE.read_text(encoding="utf-8").splitlines():
                    try:
                        self._count(json.loads(line))
                    except Exception:
                        continue
        except OSError:
            pass

    def _count(self, e: dict) -> None:
        ev = e.get("event")
        if ev not in TRACKED:
            return
        self.counters[ev] += 1
        if self.first_event is None:
            self.first_event = e.get("ts")
        if e.get("visitor"):
            self.unique[ev].add(e["visitor"])
        if ev == "paid_intent_click" and e.get("tier"):
            self.tiers[e["tier"]] += 1

    def log(self, event: str, visitor: str, **extra: Any) -> None:
        rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": event,
               "visitor": visitor, **{k: v for k, v in extra.items() if v is not None}}
        with self.lock:
            self._count(rec)
            try:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                with EVENTS_FILE.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except OSError:
                pass

    def snapshot(self) -> dict:
        with self.lock:
            scans = self.counters["sample_run"] + self.counters["external_scan"]
            pro = self.tiers["pro"]
            c = {k: self.counters[k] for k in TRACKED}
            return {
                "counters": c,
                "unique_visitors": {k: len(self.unique[k]) for k in TRACKED},
                "paid_intent_by_tier": {"pro": self.tiers["pro"], "team": self.tiers["team"]},
                "totals": {"scans": scans, "external_scans": self.counters["external_scan"]},
                "criteria_48h": {
                    "pass": ">=30 repo scans OR >=25 GitHub Action installs/stars, AND >=5 clicks on $99/mo Pro",
                    "kill": "<15 repo scans OR <3 Pro-intent clicks",
                    "scans": scans, "pro_intent_clicks": pro,
                    "note": "Evaluate at T+48h from first launch-post publication. GitHub Action installs/stars are tracked separately.",
                },
                "first_event_at": self.first_event,
                "process_started_at": self.started_at,
                "storage": "JSONL on local disk (ephemeral on Render free tier) + in-memory counters",
            }


telemetry = Telemetry()


def visitor_id(request: Request) -> str:
    ip = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "")
    ua = request.headers.get("user-agent", "")
    salt = os.environ.get("VISITOR_SALT", "ms002")
    return hashlib.sha256(f"{salt}|{ip}|{ua}".encode()).hexdigest()[:16]


def is_bot(request: Request) -> bool:
    ua = request.headers.get("user-agent", "").lower()
    return any(b in ua for b in ("bot", "crawl", "spider", "render-health", "uptime", "curl/", "python-httpx")) and "mozilla" not in ua


# simple per-visitor scan throttle to protect the shared GitHub rate limit
_scan_times: dict[str, deque] = defaultdict(deque)


def throttled(visitor: str, limit: int = 12, window: int = 600) -> bool:
    now = time.time()
    q = _scan_times[visitor]
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    return False


# ---------------------------------------------------------------- models
class ScanIn(BaseModel):
    repo: str = Field("", max_length=300)
    sample: bool = False


class IntentIn(BaseModel):
    tier: str = Field("pro", max_length=20)
    repo: str | None = Field(None, max_length=300)


class EmailIn(BaseModel):
    email: str = Field(..., max_length=254)
    tier: str = Field("pro", max_length=20)
    repo: str | None = Field(None, max_length=300)
    company: str | None = Field(None, max_length=200)  # honeypot


def _tier(t: str | None) -> str:
    return "team" if (t or "").lower() == "team" else "pro"


# ---------------------------------------------------------------- routes
@app.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok"})


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    if not is_bot(request):
        ref = request.headers.get("referer")
        src = request.query_params.get("src")
        telemetry.log("page_view", visitor_id(request), src=src[:60] if src else None,
                      referrer=ref[:200] if ref else None)
    html = (BASE / "static" / "index.html").read_text(encoding="utf-8").replace("{{SAMPLE_REPO}}", SAMPLE_REPO)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.post("/api/scan")
async def api_scan(body: ScanIn, request: Request) -> JSONResponse:
    vid = visitor_id(request)
    if throttled(vid):
        return JSONResponse({"error": "Too many scans from this browser. Please wait a few minutes."}, status_code=429)
    is_sample = body.sample or body.repo.strip().lower() == SAMPLE_REPO
    target = SAMPLE_REPO if body.sample else body.repo
    try:
        report = await scan(target)
    except ScanError as e:
        telemetry.log("scan_error", vid, status=e.status, repo=target[:120])
        headers = {"Retry-After": str(e.retry_after)} if e.retry_after else None
        return JSONResponse({"error": e.message, "status": e.status}, status_code=e.status, headers=headers)
    report["scan_type"] = "sample" if is_sample else "external"
    telemetry.log("sample_run" if is_sample else "external_scan", vid,
                  repo=report["repository"], score=report["score"])
    return JSONResponse(report)


@app.post("/api/intent")
async def api_intent(body: IntentIn, request: Request) -> JSONResponse:
    tier = _tier(body.tier)
    telemetry.log("paid_intent_click", visitor_id(request), tier=tier, repo=(body.repo or None))
    return JSONResponse({"ok": True, "tier": tier})


@app.post("/api/email")
async def api_email(body: EmailIn, request: Request) -> JSONResponse:
    email = body.email.strip().lower()
    if body.company:  # honeypot filled by bots
        return JSONResponse({"ok": True})
    if not EMAIL_RE.match(email):
        return JSONResponse({"error": "Please enter a valid email address."}, status_code=400)
    telemetry.log("email_capture", visitor_id(request), tier=_tier(body.tier), email=email, repo=(body.repo or None))
    return JSONResponse({"ok": True})


@app.get("/api/metrics")
async def api_metrics(request: Request) -> Response:
    key = request.query_params.get("key") or request.headers.get("x-metrics-key")
    expected = os.environ.get("METRICS_KEY") or DEFAULT_METRICS_KEY
    if not key or not secrets.compare_digest(key, expected):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    snap = telemetry.snapshot()
    if request.query_params.get("events") == "1":
        try:
            lines = EVENTS_FILE.read_text(encoding="utf-8").splitlines()[-500:] if EVENTS_FILE.exists() else []
        except OSError:
            lines = []
        evs = []
        for ln in lines:
            try:
                e = json.loads(ln)
                if "email" in e:  # never echo captured emails in listings beyond domain
                    e["email"] = "***@" + e["email"].split("@")[-1]
                evs.append(e)
            except Exception:
                pass
        snap["recent_events"] = evs
    return JSONResponse(snap, headers={"Cache-Control": "no-store"})
