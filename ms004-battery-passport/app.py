"""MS-004: EU Battery Passport Annex XIII Compliance Checker & Sample QR/JSON-LD Generator.

Render free-tier FastAPI service. $0 dependencies beyond FastAPI/uvicorn/segno.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import re
import threading
import uuid
from collections import Counter
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

import checker
from annex13 import CATEGORIES, FIELDS, TIER_LABELS
from samples import SAMPLE_EV, SAMPLE_INDUSTRIAL_INCOMPLETE

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
EVENTS_FILE = DATA_DIR / "events.jsonl"
DEFAULT_METRICS_KEY = "ms004-metrics-2026"
OWNER_COOKIE = "ms004_owner"
VID_COOKIE = "ms004_vid"

EVENT_TYPES = ["page_view", "sample_run", "external_scan", "paid_intent_click", "email_capture",
               "qr_download", "jsonld_download", "passport_view"]
CLIENT_EVENTS = {"paid_intent_click"}
PAID_TIERS = {"smb_199", "importer_499"}

app = FastAPI(title="EU Battery Passport Annex XIII Checker (MS-004)", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

_lock = threading.Lock()
_counters: Counter = Counter()
_paid_by_tier: Counter = Counter()
_unique_external: set[str] = set()
_unique_visitors: set[str] = set()
_emails: dict[str, dict] = {}
_first_event_at: str | None = None
_checks: dict[str, dict] = {}
_passports: dict[tuple[str, str], str] = {}
_started_at = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def _replay() -> None:
    """Reload counters from the JSONL file on startup (survives restarts while the disk persists)."""
    global _first_event_at
    if not EVENTS_FILE.exists():
        return
    try:
        for line in EVENTS_FILE.read_text(encoding="utf-8").splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            _apply(ev)
    except OSError:
        pass


def _apply(ev: dict) -> None:
    global _first_event_at
    t = ev.get("event")
    if t not in EVENT_TYPES:
        return
    if _first_event_at is None:
        _first_event_at = ev.get("ts")
    _counters[t] += 1
    if t == "paid_intent_click" and ev.get("tier"):
        _paid_by_tier[ev["tier"]] += 1
    if t == "external_scan" and ev.get("payload_hash"):
        _unique_external.add(ev["payload_hash"])
    if t == "page_view" and ev.get("vid") and not ev.get("owner"):
        _unique_visitors.add(ev["vid"])
    if t == "email_capture" and ev.get("email"):
        _emails[ev["email"].lower()] = {"email": ev["email"], "tier": ev.get("tier"), "ts": ev.get("ts"),
                                        "company": ev.get("company", "")}


_replay()


def log_event(event: str, request: Request | None = None, **props) -> dict:
    ev = {"ts": _now(), "event": event}
    if request is not None:
        ev["vid"] = getattr(request.state, "vid", None)
        ev["owner"] = bool(getattr(request.state, "owner", False))
        ref = request.headers.get("referer")
        if ref:
            ev["referrer"] = ref[:300]
        src = request.query_params.get("src") or request.headers.get("x-ms-src")
        if src:
            ev["src"] = src[:80]
    ev.update({k: v for k, v in props.items() if v is not None})
    with _lock:
        _apply(ev)
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            with EVENTS_FILE.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
        except OSError:
            pass
    print("EVENT " + json.dumps(ev, ensure_ascii=False), flush=True)
    return ev


@app.middleware("http")
async def visitor_middleware(request: Request, call_next):
    vid = request.cookies.get(VID_COOKIE)
    new_vid = False
    if not vid or not re.fullmatch(r"[a-f0-9]{16}", vid):
        vid = uuid.uuid4().hex[:16]
        new_vid = True
    request.state.vid = vid
    owner = request.cookies.get(OWNER_COOKIE) == "1"
    if request.query_params.get("owner") == "1" or request.query_params.get("internal") == "1":
        owner = True
    request.state.owner = owner
    response = await call_next(request)
    if new_vid:
        response.set_cookie(VID_COOKIE, vid, max_age=60 * 60 * 24 * 90, samesite="lax", httponly=True)
    if owner and request.cookies.get(OWNER_COOKIE) != "1":
        response.set_cookie(OWNER_COOKIE, "1", max_age=60 * 60 * 24 * 90, samesite="lax")
    return response


def base_url(request: Request) -> str:
    env = os.environ.get("PUBLIC_BASE_URL")
    if env:
        return env.rstrip("/")
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", request.url.netloc))
    return f"{proto}://{host}"


# ----------------------------------------------------------------- pages
@app.get("/healthz", response_class=PlainTextResponse)
def healthz():
    return PlainTextResponse("OK", status_code=200)


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    log_event("page_view", request)
    html = (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html)


@app.get("/api/fields")
def api_fields():
    return {"categories": CATEGORIES, "tiers": TIER_LABELS,
            "fields": [{k: f[k] for k in ("key", "label", "tier", "ref", "kind")} | {"applies": f.get("applies", "all")}
                       for f in FIELDS]}


@app.get("/api/sample")
def api_sample(which: str = "ev"):
    return SAMPLE_INDUSTRIAL_INCOMPLETE if which == "industrial" else SAMPLE_EV


def _store_check(result: dict, request: Request) -> dict:
    n = result["_normalized"]
    check_id = uuid.uuid4().hex[:12]
    passport_url = canonical = None
    if result["identifier_ready"]:
        passport_url = checker.digital_link(base_url(request), n["gtin"], n["serial_number"])
        canonical = checker.gs1_canonical(n["gtin"], n["serial_number"])
    jsonld = checker.build_jsonld(result, passport_url, canonical)
    public_result = {k: v for k, v in result.items() if k != "_normalized"}
    record = {"result": public_result, "jsonld": jsonld, "passport_url": passport_url, "canonical": canonical,
              "normalized": n, "created": _now()}
    with _lock:
        if len(_checks) > 2000:
            for k in list(_checks)[:500]:
                _checks.pop(k, None)
        _checks[check_id] = record
        if passport_url:
            _passports[(checker.gtin14(n["gtin"]), n["serial_number"])] = check_id
    out = dict(public_result)
    out.update({
        "check_id": check_id,
        "passport_url": passport_url,
        "gs1_canonical_digital_link": canonical,
        "qr": ({"svg_url": f"/api/qr/{check_id}.svg", "png_url": f"/api/qr/{check_id}.png",
                "encoded": passport_url} if passport_url else None),
        "qr_note": (None if passport_url else
                    "QR not generated: a valid GTIN and serial number are needed to build the GS1 Digital Link identifier."),
        "jsonld_url": f"/api/jsonld/{check_id}",
        "jsonld": jsonld,
    })
    return out


async def _read_payload(request: Request) -> tuple[dict, str]:
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Body must be JSON")
    source = "form"
    if isinstance(body, dict) and "data" in body and isinstance(body["data"], dict):
        source = str(body.get("source", "form"))
        body = body["data"]
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Payload must be a JSON object of Annex XIII fields")
    if len(json.dumps(body)) > 200_000:
        raise HTTPException(status_code=413, detail="Payload too large")
    return body, source


@app.post("/api/check")
async def api_check(request: Request):
    data, source = await _read_payload(request)
    try:
        result = checker.check(data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    is_sample = source == "sample" or data == SAMPLE_EV or data == SAMPLE_INDUSTRIAL_INCOMPLETE
    payload_hash = _hash(json.dumps(data, sort_keys=True, ensure_ascii=False))
    log_event("sample_run" if is_sample else "external_scan", request,
              payload_hash=payload_hash, score=result["score"], category=result["category"],
              source="sample" if is_sample else source, fields_provided=sum(1 for v in data.values() if v not in (None, "", [])))
    return _store_check(result, request)


def _get_check(check_id: str) -> dict:
    rec = _checks.get(check_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Unknown or expired check id. Run the checker again.")
    return rec


@app.get("/api/qr/{check_id}.svg")
def qr_svg(check_id: str, request: Request, download: int = 0):
    rec = _get_check(check_id)
    if not rec["passport_url"]:
        raise HTTPException(status_code=409, detail="No QR: GTIN and serial number required")
    log_event("qr_download", request, check_id=check_id, format="svg")
    headers = {"Content-Disposition": f'attachment; filename="battery-passport-qr-{check_id}.svg"'} if download else {}
    return Response(checker.qr_svg(rec["passport_url"]), media_type="image/svg+xml", headers=headers)


@app.get("/api/qr/{check_id}.png")
def qr_png(check_id: str, request: Request, download: int = 0):
    rec = _get_check(check_id)
    if not rec["passport_url"]:
        raise HTTPException(status_code=409, detail="No QR: GTIN and serial number required")
    log_event("qr_download", request, check_id=check_id, format="png")
    headers = {"Content-Disposition": f'attachment; filename="battery-passport-qr-{check_id}.png"'} if download else {}
    return Response(checker.qr_png(rec["passport_url"]), media_type="image/png", headers=headers)


@app.get("/api/jsonld/{check_id}")
def jsonld(check_id: str, request: Request, download: int = 1):
    rec = _get_check(check_id)
    log_event("jsonld_download", request, check_id=check_id)
    headers = {"Content-Disposition": f'attachment; filename="battery-passport-{check_id}.jsonld"'} if download else {}
    return Response(json.dumps(rec["jsonld"], indent=2, ensure_ascii=False), media_type="application/ld+json",
                    headers=headers)


def _passport_page(gtin14: str, serial: str, request: Request) -> HTMLResponse:
    log_event("passport_view", request, gtin=gtin14)
    cid = _passports.get((gtin14, serial))
    esc = lambda s: (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    if not cid or cid not in _checks:
        body = (f"<h1>Battery passport not found on this server</h1><p>Identifier: (01) {esc(gtin14)} (21) {esc(serial)}</p>"
                "<p>This free demo keeps generated passports only while the server is running. "
                "<a href='/'>Run the checker</a> to regenerate it.</p>")
        return HTMLResponse(_wrap(body), status_code=404)
    rec = _checks[cid]
    pub = rec["jsonld"]["bp:publicInformation"]
    rows = []

    def add(label, val):
        if isinstance(val, dict):
            if "value" in val:
                val = f"{val['value']} {val.get('unitText', '')}".strip() if val["value"] is not None else None
            else:
                val = ", ".join(f"{k}: {v}" for k, v in val.items() if v not in (None, "", []))
        if isinstance(val, list):
            val = ", ".join(map(str, val))
        if val in (None, "", []):
            val = "— not provided"
        rows.append(f"<tr><th>{esc(label)}</th><td>{esc(val)}</td></tr>")

    add("Battery category", pub.get("batteryCategory"))
    m = pub.get("manufacturer") or {}
    add("Manufacturer", m.get("name"))
    add("Manufacturer address", m.get("address"))
    add("EU operator contact", m.get("contactPoint"))
    add("Model identifier", pub.get("modelIdentifier"))
    add("Serial number", serial)
    add("GTIN", gtin14)
    add("Place of manufacture", pub.get("manufacturingPlace"))
    add("Date of manufacture", pub.get("manufacturingDate"))
    add("Weight", pub.get("weight"))
    add("Chemistry", pub.get("chemistry"))
    add("Hazardous substances", pub.get("hazardousSubstances"))
    add("Critical raw materials", pub.get("criticalRawMaterials"))
    add("Usable extinguishing agent", pub.get("usableExtinguishingAgent"))
    cf = pub.get("carbonFootprint") or {}
    add("Carbon footprint (kg CO2e/kWh)", cf.get("totalKgCO2ePerKWh"))
    add("Carbon footprint performance class", cf.get("performanceClass"))
    rc = pub.get("recycledContent") or {}
    add("Recycled content Co / Li / Ni / Pb (%)", " / ".join(str(rc.get(k)) if rc.get(k) is not None else "—" for k in
                                                         ("cobaltPercent", "lithiumPercent", "nickelPercent", "leadPercent")))
    add("Rated capacity", pub.get("ratedCapacity"))
    v = pub.get("voltage") or {}
    add("Voltage min / nominal / max (V)", f"{v.get('minimumV')} / {v.get('nominalV')} / {v.get('maximumV')}")
    lt = pub.get("expectedLifetime") or {}
    add("Expected lifetime (cycles)", lt.get("cycles"))
    rte = pub.get("roundTripEfficiency") or {}
    add("Round-trip efficiency initial / 50% cycle life (%)", f"{rte.get('initialPercent')} / {rte.get('at50PercentCycleLifePercent')}")
    add("EU declaration of conformity", pub.get("euDeclarationOfConformity"))
    add("Due diligence report", pub.get("dueDiligenceReportUrl"))
    add("Waste battery information", pub.get("wasteBatteryInformation"))
    score = rec["result"]["score"]
    body = (f"<p class='tag'>PUBLIC VIEW · Annex XIII point 1 · Regulation (EU) 2023/1542</p>"
            f"<h1>Digital Battery Passport (sample)</h1>"
            f"<p>Identifier (GS1 Digital Link): <code>(01) {esc(gtin14)} (21) {esc(serial)}</code></p>"
            f"<p>Annex XIII readiness score of submitted data: <strong>{score}/100</strong></p>"
            f"<table>{''.join(rows)}</table>"
            f"<p><a href='/api/jsonld/{cid}'>Download JSON-LD</a> · <a href='/api/qr/{cid}.svg?download=1'>QR (SVG)</a></p>"
            "<p class='muted'>Demo page. Restricted tiers (legitimate interest, authorities) are intentionally not shown publicly. "
            "Not an official EU registry record.</p><p><a href='/'>← Back to the checker</a></p>")
    return HTMLResponse(_wrap(body))


def _wrap(body: str) -> str:
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Digital Battery Passport</title><link rel='stylesheet' href='/static/style.css'></head>"
            f"<body><main class='passport'>{body}</main></body></html>")


@app.get("/01/{gtin}/21/{serial}", response_class=HTMLResponse)
def passport(gtin: str, serial: str, request: Request):
    if not re.fullmatch(r"\d{14}", gtin):
        raise HTTPException(status_code=404, detail="Invalid GTIN in identifier")
    return _passport_page(gtin, serial, request)


# ----------------------------------------------------------------- telemetry
@app.post("/api/event")
async def api_event(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Body must be JSON")
    event = body.get("event") if isinstance(body, dict) else None
    if event not in CLIENT_EVENTS:
        raise HTTPException(status_code=400, detail=f"event must be one of {sorted(CLIENT_EVENTS)}")
    tier = str(body.get("tier") or "smb_199")
    if tier not in PAID_TIERS:
        tier = "smb_199"
    log_event(event, request, tier=tier, check_id=body.get("check_id"))
    return {"ok": True, "event": event, "tier": tier}


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")


@app.post("/api/email")
async def api_email(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Body must be JSON")
    email = str(body.get("email", "")).strip() if isinstance(body, dict) else ""
    if not EMAIL_RE.match(email) or len(email) > 200:
        raise HTTPException(status_code=422, detail="Please enter a valid email address")
    tier = str(body.get("tier") or "smb_199")
    if tier not in PAID_TIERS:
        tier = "smb_199"
    company = str(body.get("company", ""))[:120]
    log_event("email_capture", request, email=email, tier=tier, company=company or None)
    return {"ok": True, "message": "Thanks. We'll email you when hosted production passports open. No charge today."}


def _metrics_key() -> str:
    return os.environ.get("METRICS_KEY") or DEFAULT_METRICS_KEY


@app.get("/api/metrics")
def api_metrics(request: Request, key: str = Query(default="")):
    supplied = key or request.headers.get("x-metrics-key", "")
    if not hmac.compare_digest(supplied, _metrics_key()):
        raise HTTPException(status_code=403, detail="Forbidden")
    with _lock:
        counters = {t: int(_counters.get(t, 0)) for t in EVENT_TYPES}
        uniq_ext = len(_unique_external)
        emails = list(_emails.values())
        by_tier = dict(_paid_by_tier)
    ext = counters["external_scan"]
    paid = counters["paid_intent_click"]
    return {
        "service": "ms004-battery-passport",
        "started_at": _started_at,
        "first_event_at": _first_event_at,
        "generated_at": _now(),
        "counters": counters,
        "paid_intent_by_tier": by_tier,
        "unique_external_payloads": uniq_ext,
        "unique_non_owner_visitors": len(_unique_visitors),
        "unique_emails": len(emails),
        "emails": emails,
        "criteria": {
            "pass": ">=10 unique battery spec sheets / Annex XIII checklists submitted AND >=3 clicks on the $199/mo button within 48h",
            "kill": "<5 real battery spec uploads OR 0 paid-intent clicks after 48h",
            "external_submissions": ext,
            "unique_external_payloads": uniq_ext,
            "paid_intent_clicks": paid,
            "pass_met": uniq_ext >= 10 and paid >= 3,
            "kill_signal": uniq_ext < 5 or paid == 0,
        },
        "notes": "Owner/internal traffic can be tagged by opening the site with ?owner=1; those events carry owner=true. /healthz is not counted.",
    }
