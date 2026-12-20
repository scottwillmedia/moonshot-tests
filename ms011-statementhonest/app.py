"""MS-011 StatementHonest - pay-per-statement bank PDF -> CSV / QBO / Xero with balance proof.

FastAPI + Uvicorn + pypdf + reportlab (Render free tier). Uploaded PDFs are parsed in memory only
and discarded after the response is built; nothing from an upload is written to disk.
Telemetry (counts only, plus waitlist emails) is stored in SQLite under DATA_DIR.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import re
import sqlite3
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from parser import EXPORTERS, FREE_PAGE_LIMIT, ParseError, parse_statement

BASE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE, "static")
DEFAULT_METRICS_KEY = "ms011-metrics-2026"
DEFAULT_BASE_URL = "https://statementhonest.onrender.com"
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
SERVICE = "ms011-statementhonest"

EVENT_TYPES = {
    "page_view", "bank_page_view", "external_upload", "sample_run", "upload_error",
    "balance_check_pass", "balance_check_fail",
    "format_preview", "format_download", "paid_intent_click", "email_capture", "sample_download",
}
TIERS = {"single_5": "$5 per statement", "pack_19": "$19 for 5 statements"}
FORMATS = {"csv", "qbo", "xero"}
BOT_RE = re.compile(
    r"bot|crawl|spider|slurp|bingpreview|headless|phantom|curl|wget|python-requests|python-urllib|"
    r"go-http-client|httpx|aiohttp|scrapy|uptime|pingdom|monitor|render-health|kube-probe|"
    r"facebookexternalhit|preview|lighthouse|pagespeed", re.I)
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")

BANKS = {
    "chase": {
        "name": "Chase", "title": "Chase Bank Statement PDF to CSV, QuickBooks (QBO) & Xero",
        "h1": "Convert Chase bank statement PDFs to CSV, QuickBooks or Xero - with a balance proof",
        "desc": "Free Chase checking statement PDF to CSV converter. Reads Chase's Amount / Balance layout "
                "(deposits positive, withdrawals negative), checks Beginning Balance + Deposits - Withdrawals = "
                "Ending Balance, and exports CSV, QuickBooks QBO and Xero CSV.",
        "notes": [
            "Chase checking statements list each transaction with a signed <b>Amount</b> (withdrawals shown as negative) and a running <b>Balance</b>.",
            "The summary box at the top shows <b>Beginning Balance</b>, <b>Deposits and Additions</b>, <b>Withdrawals</b> and <b>Ending Balance</b> - StatementHonest compares its own totals with these.",
            "Dates are usually <b>MM/DD</b> without a year; the year is taken from the statement period at the top of page 1.",
            "Tip: download the PDF from chase.com (Statements & documents) rather than printing to PDF from a screenshot, so the text layer stays intact.",
        ],
    },
    "td": {
        "name": "TD Canada Trust / TD Bank", "title": "TD Bank Statement PDF to CSV, QuickBooks (QBO) & Xero",
        "h1": "Convert TD Canada Trust / TD Bank statement PDFs to CSV, QuickBooks or Xero",
        "desc": "Free TD bank statement PDF to CSV converter for TD Canada Trust and TD Bank. Reads separate "
                "Withdrawals / Deposits columns and 'NOV 03' style dates, verifies the balance, exports CSV, QBO and Xero.",
        "notes": [
            "TD statements typically use separate <b>Withdrawals</b> and <b>Deposits</b> columns plus a <b>Balance</b> column.",
            "Dates are often written as <b>OCT 31</b> / <b>NOV 03</b>; StatementHonest adds the correct year from the statement period, including periods that cross New Year.",
            "Canadian statements are exported in <b>CAD</b> in the QBO/OFX file.",
            "Both TD Canada Trust (Canada) and TD Bank (US) layouts with separate debit/credit columns are supported.",
        ],
    },
    "rbc": {
        "name": "RBC Royal Bank", "title": "RBC Royal Bank Statement PDF to CSV, QuickBooks (QBO) & Xero",
        "h1": "Convert RBC Royal Bank statement PDFs to CSV, QuickBooks or Xero",
        "desc": "Free RBC Royal Bank statement PDF to CSV converter. Handles Withdrawals / Deposits / Balance columns, "
                "'26 Sep' dates and multi-line descriptions, verifies opening + deposits - withdrawals = closing.",
        "notes": [
            "RBC statements use <b>Withdrawals ($)</b>, <b>Deposits ($)</b> and <b>Balance ($)</b> columns.",
            "Dates appear as <b>26 Sep</b> and descriptions often continue on a second line (reference numbers) - continuation lines are merged into the transaction above.",
            "Multi-page RBC statements are read up to the free 3-page preview.",
        ],
    },
    "bank-of-america": {
        "name": "Bank of America", "title": "Bank of America (BofA) Statement PDF to CSV, QuickBooks (QBO) & Xero",
        "h1": "Convert Bank of America statement PDFs to CSV, QuickBooks or Xero",
        "desc": "Free Bank of America statement PDF to CSV converter. Understands BofA's sections - 'Deposits and other "
                "additions' and 'Withdrawals and other subtractions' - and verifies beginning + deposits - withdrawals = ending.",
        "notes": [
            "Bank of America groups activity into <b>Deposits and other additions</b> and <b>Withdrawals and other subtractions</b>, with a single unsigned <b>Amount</b> column.",
            "StatementHonest uses the section heading to decide whether each amount is money in or money out.",
            "Dates are usually <b>MM/DD/YY</b>. Section totals are cross-checked against the extracted rows.",
        ],
    },
    "wells-fargo": {
        "name": "Wells Fargo", "title": "Wells Fargo Statement PDF to CSV, QuickBooks (QBO) & Xero",
        "h1": "Convert Wells Fargo statement PDFs to CSV, QuickBooks or Xero",
        "desc": "Free Wells Fargo statement PDF to CSV converter. Reads Deposits/Credits and Withdrawals/Debits columns "
                "and the ending daily balance, verifies the math, exports CSV, QuickBooks QBO and Xero CSV.",
        "notes": [
            "Wells Fargo statements list <b>Deposits/Credits</b> before <b>Withdrawals/Debits</b>, then an <b>Ending daily balance</b>.",
            "The running balance is used to double-check whether each amount is a deposit or a withdrawal.",
            "Multi-page statements: the free preview reads the first 3 pages and proves the math up to the last balance shown.",
        ],
    },
    "bmo": {
        "name": "BMO", "title": "BMO Bank Statement PDF to CSV, QuickBooks (QBO) & Xero",
        "h1": "Convert BMO statement PDFs to CSV, QuickBooks or Xero",
        "desc": "Free BMO (Bank of Montreal) statement PDF to CSV converter. Reads Debit / Credit / Balance columns and "
                "'Oct. 30' dates, verifies opening + credits - debits = closing, exports CSV, QBO and Xero.",
        "notes": [
            "BMO statements use <b>Debit</b>, <b>Credit</b> and <b>Balance</b> columns.",
            "Dates are often written as <b>Oct. 30</b> or <b>Nov. 01</b>; the year comes from the statement period.",
            "QBO/OFX exports are marked <b>CAD</b> for Canadian statements.",
        ],
    },
}

app = FastAPI(title="MS-011 StatementHonest", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

_lock = threading.Lock()
_rate: dict[str, list[float]] = defaultdict(list)
_sample_cache: dict[str, bytes] = {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def base_url() -> str:
    return (os.environ.get("PUBLIC_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def _data_dir() -> str:
    d = os.environ.get("DATA_DIR", os.path.join(BASE, "data"))
    os.makedirs(d, exist_ok=True)
    return d


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(os.path.join(_data_dir(), "metrics.sqlite3"), timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, event TEXT, "
                 "visitor TEXT, path TEXT, referrer TEXT, utm_source TEXT, props TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS emails (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, email TEXT UNIQUE, "
                 "tier TEXT, role TEXT, visitor TEXT)")
    return conn


def client_ip(req: Request) -> str:
    xff = req.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return req.client.host if req.client else "unknown"


def visitor_id(req: Request) -> str:
    salt = os.environ.get("VISITOR_SALT", "ms011")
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


def log_event(req: Request, etype: str, **props) -> None:
    assert etype in EVENT_TYPES, etype
    if is_bot(req):
        return
    with _lock:
        try:
            conn = _db()
            with conn:
                conn.execute("INSERT INTO events (ts, event, visitor, path, referrer, utm_source, props) VALUES (?,?,?,?,?,?,?)",
                             (_now(), etype, visitor_id(req), req.url.path, (req.headers.get("referer") or "")[:300],
                              str(req.query_params.get("utm_source") or props.pop("utm_source", "") or "")[:80],
                              json.dumps(props, default=str)))
            conn.close()
        except sqlite3.Error:
            pass


def sample_pdf_bytes() -> bytes:
    if "pdf" not in _sample_cache:
        path = os.path.join(BASE, "samples", "sample_bank_statement.pdf")
        if os.path.exists(path):
            with open(path, "rb") as fh:
                _sample_cache["pdf"] = fh.read()
        else:
            import sys
            sys.path.insert(0, os.path.join(BASE, "tests"))
            from generate_fixtures import render, statements  # type: ignore
            _sample_cache["pdf"] = render(statements()["chase"])
    return _sample_cache["pdf"]


# ------------------------------------------------------------------ pages
def _render_index(bank_slug: str | None = None) -> str:
    with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as fh:
        page = fh.read()
    b = base_url()
    bank = BANKS.get(bank_slug or "")
    if bank:
        title = f"{bank['title']} | StatementHonest"
        desc = bank["desc"]
        canonical = f"{b}/banks/{bank_slug}"
        hero_h1 = bank["h1"]
        notes = "".join(f"<li>{n}</li>" for n in bank["notes"])
        bank_block = (f'<section class="card bank-notes" id="bank-notes"><h2>{html.escape(bank["name"])} statement layout notes</h2>'
                      f"<ul>{notes}</ul></section>")
    else:
        title = "Bank Statement PDF to CSV, QuickBooks (QBO) & Xero Converter with Balance Proof | StatementHonest"
        desc = ("Free bank statement PDF to CSV converter for Chase, TD, RBC, Bank of America, Wells Fargo and BMO. "
                "Every conversion shows a verified math balance check. Pay per statement - zero subscription.")
        canonical = f"{b}/"
        hero_h1 = "Bank statement PDF to CSV, QuickBooks &amp; Xero - with a verified balance proof"
        bank_block = ""
    links = " ".join(f'<a href="/banks/{s}">{html.escape(v["name"])}</a>' for s, v in BANKS.items())
    ld = {
        "@context": "https://schema.org", "@type": "SoftwareApplication",
        "name": "StatementHonest", "applicationCategory": "FinanceApplication", "operatingSystem": "Web",
        "url": canonical, "description": desc,
        "offers": [
            {"@type": "Offer", "price": "0", "priceCurrency": "USD", "description": "Free 3-page preview with balance proof"},
            {"@type": "Offer", "price": "5", "priceCurrency": "USD", "description": "$5 per statement (early access)"},
            {"@type": "Offer", "price": "19", "priceCurrency": "USD", "description": "$19 for 5 statements (early access)"},
        ],
    }
    repl = {
        "{{TITLE}}": html.escape(title), "{{DESC}}": html.escape(desc), "{{CANONICAL}}": canonical,
        "{{BASE}}": b, "{{H1}}": hero_h1, "{{BANK_BLOCK}}": bank_block, "{{BANK_LINKS}}": links,
        "{{JSONLD}}": json.dumps(ld).replace("</", "<\\/"), "{{BANK_SLUG}}": bank_slug or "",
    }
    for k, v in repl.items():
        page = page.replace(k, v)
    return page


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    log_event(request, "page_view")
    return HTMLResponse(_render_index())


@app.get("/banks/{slug}", response_class=HTMLResponse)
def bank_page(request: Request, slug: str):
    if slug not in BANKS:
        raise HTTPException(404, "Unknown bank page.")
    log_event(request, "bank_page_view", bank=slug)
    return HTMLResponse(_render_index(slug))


@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": SERVICE, "time": _now()}


@app.get("/robots.txt")
def robots():
    return Response(f"User-agent: *\nAllow: /\nDisallow: /api/\n\nSitemap: {base_url()}/sitemap.xml\n",
                    media_type="text/plain")


@app.get("/sitemap.xml")
def sitemap():
    b = base_url()
    urls = [f"{b}/"] + [f"{b}/banks/{s}" for s in BANKS]
    body = "".join(f"<url><loc>{u}</loc><changefreq>weekly</changefreq></url>" for u in urls)
    return Response(f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>\n',
                    media_type="application/xml")


@app.get("/sample.pdf")
def sample_pdf(request: Request):
    if request.query_params.get("download"):
        log_event(request, "sample_download")
    return Response(sample_pdf_bytes(), media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="statementhonest_sample_bank_statement.pdf"'})


# ------------------------------------------------------------------ parsing
def _result_payload(result: dict, source: str) -> dict:
    result = dict(result)
    result["source"] = source
    if result.get("ok"):
        result["exports"] = {fmt: fn(result) for fmt, (fn, _, _) in EXPORTERS.items()}
    return result


def _log_parse(req: Request, result: dict, source: str, data: bytes, name: str) -> None:
    props = {"file_sha256": hashlib.sha256(data).hexdigest()[:16], "file_bytes": len(data),
             "pages_total": result.get("pages_total"), "pages_parsed": result.get("pages_parsed"),
             "bank": result.get("bank"), "ok": bool(result.get("ok")), "code": result.get("code"),
             "filename_ext": os.path.splitext(name)[1].lower()[:10]}
    if result.get("ok"):
        bc = result["balance_check"]
        props.update({"transactions": result["transaction_count"], "balance_passed": bc["passed"],
                      "difference": bc["difference"], "truncated": result["truncated"]})
    log_event(req, "sample_run" if source == "sample" else "external_upload", **props)
    if result.get("ok"):
        log_event(req, "balance_check_pass" if result["balance_check"]["passed"] else "balance_check_fail",
                  source=source, bank=result.get("bank"))
    elif source != "sample":
        log_event(req, "upload_error", code=result.get("code"))


@app.post("/api/parse")
async def api_parse(request: Request, file: UploadFile = File(...)):
    if not rate_ok(request, "parse", 20):
        raise HTTPException(429, "Too many uploads from this connection. Please wait a minute.")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    name = os.path.basename(file.filename or "upload.pdf")[:120]
    try:
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "File is larger than the 15 MB limit.")
        if not data.lstrip()[:5].startswith(b"%PDF"):
            result = {"ok": False, "code": "not_pdf", "error": "Please upload a PDF file (bank statement downloaded from online banking)."}
        else:
            try:
                result = parse_statement(data, FREE_PAGE_LIMIT)
            except ParseError as e:
                result = {"ok": False, "code": e.code, "error": str(e)}
        _log_parse(request, result, "upload", data, name)
        return JSONResponse(_result_payload(result, "upload"))
    finally:
        del data  # in-memory only: drop the upload bytes as soon as the response is built


@app.post("/api/parse-sample")
def api_parse_sample(request: Request):
    if not rate_ok(request, "parse", 20):
        raise HTTPException(429, "Too many requests. Please wait a minute.")
    data = sample_pdf_bytes()
    result = parse_statement(data, FREE_PAGE_LIMIT)
    _log_parse(request, result, "sample", data, "sample_bank_statement.pdf")
    return JSONResponse(_result_payload(result, "sample"))


# ------------------------------------------------------------------ telemetry events, intent, email
async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else {}
    except Exception:
        return {}


@app.post("/api/event")
async def api_event(request: Request):
    body = await _json_body(request)
    etype = str(body.get("event", ""))
    fmt = str(body.get("format", "")).lower()
    if etype not in ("format_preview", "format_download") or fmt not in FORMATS:
        raise HTTPException(400, "Unknown event.")
    if not rate_ok(request, "event", 120):
        raise HTTPException(429, "Too many requests.")
    src = str(body.get("source", ""))[:20]
    log_event(request, etype, format=fmt, source=src)
    return {"ok": True}


@app.post("/api/intent")
async def api_intent(request: Request):
    body = await _json_body(request)
    tier = str(body.get("tier", ""))
    if tier not in TIERS:
        raise HTTPException(400, "Unknown tier.")
    if not rate_ok(request, "intent", 60):
        raise HTTPException(429, "Too many requests.")
    log_event(request, "paid_intent_click", tier=tier, tier_label=TIERS[tier], source=str(body.get("source", ""))[:20],
              utm_source=str(body.get("utm_source", ""))[:80])
    return {"ok": True, "tier": tier, "label": TIERS[tier]}


@app.post("/api/email")
async def api_email(request: Request):
    body = await _json_body(request)
    email = str(body.get("email", "")).strip().lower()
    tier = str(body.get("tier", "")) or "unspecified"
    role = str(body.get("role", ""))[:60]
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise HTTPException(400, "Please enter a valid email address.")
    if tier not in TIERS and tier != "unspecified":
        tier = "unspecified"
    if not rate_ok(request, "email", 10):
        raise HTTPException(429, "Too many requests.")
    if not is_bot(request):
        with _lock:
            conn = _db()
            with conn:
                conn.execute("INSERT OR IGNORE INTO emails (ts, email, tier, role, visitor) VALUES (?,?,?,?,?)",
                             (_now(), email, tier, role, visitor_id(request)))
            conn.close()
        log_event(request, "email_capture", tier=tier, role=role, email_hash=hashlib.sha256(email.encode()).hexdigest()[:16])
    return {"ok": True}


# ------------------------------------------------------------------ metrics
@app.get("/api/metrics")
def api_metrics(request: Request, key: str = "", include_emails: int = 0):
    expected = os.environ.get("METRICS_KEY") or DEFAULT_METRICS_KEY
    if not hmac.compare_digest(key, expected):
        raise HTTPException(403, "Forbidden")
    with _lock:
        conn = _db()
        rows = conn.execute("SELECT ts, event, visitor, path, referrer, utm_source, props FROM events ORDER BY id").fetchall()
        emails = conn.execute("SELECT ts, email, tier, role FROM emails ORDER BY id").fetchall()
        conn.close()
    evs = [{"ts": r[0], "event": r[1], "visitor": r[2], "path": r[3], "referrer": r[4], "utm_source": r[5],
            **{f"prop_{k}": v for k, v in json.loads(r[6] or "{}").items()}} for r in rows]
    counts = {t: 0 for t in sorted(EVENT_TYPES)}
    for e in evs:
        counts[e["event"]] = counts.get(e["event"], 0) + 1
    uniq = {t: len({e["visitor"] for e in evs if e["event"] == t}) for t in counts}
    ext = [e for e in evs if e["event"] == "external_upload"]
    ext_ok = [e for e in ext if e.get("prop_ok")]
    intent = [e for e in evs if e["event"] == "paid_intent_click"]
    views = counts["page_view"] + counts["bank_page_view"]

    def by(evname, prop):
        out: dict[str, int] = defaultdict(int)
        for e in evs:
            if e["event"] == evname:
                out[str(e.get(prop))] += 1
        return dict(out)

    checked = counts["balance_check_pass"] + counts["balance_check_fail"]
    return {
        "generated_at": _now(),
        "service": SERVICE,
        "counts": counts,
        "unique_visitors": uniq,
        "page_views_total": views,
        "format_previews_by_format": by("format_preview", "prop_format"),
        "format_downloads_by_format": by("format_download", "prop_format"),
        "paid_intent_by_tier": by("paid_intent_click", "prop_tier"),
        "uploads_by_bank": by("external_upload", "prop_bank"),
        "balance_check": {
            "pass": counts["balance_check_pass"], "fail": counts["balance_check_fail"],
            "pass_rate": round(counts["balance_check_pass"] / checked, 4) if checked else None,
        },
        "demand_test": {
            "external_uploads_total": len(ext),
            "external_uploads_parsed_ok": len(ext_ok),
            "unique_external_pdfs": len({e.get("prop_file_sha256") for e in ext}),
            "unique_external_uploaders": len({e["visitor"] for e in ext}),
            "sample_runs": counts["sample_run"],
            "paid_intent_clicks_total": len(intent),
            "unique_paid_intent_clickers": len({e["visitor"] for e in intent}),
            "email_captures": len(emails),
            "pass_criteria": ">=40 external uploads AND >=6 paid-intent clicks in 48h",
            "kill_criteria": "<15 uploads OR <2 paid-intent clicks; OR balance-check pass rate <95%",
        },
        "first_event": evs[0]["ts"] if evs else None,
        "last_event": evs[-1]["ts"] if evs else None,
        "storage": "SQLite in DATA_DIR (ephemeral on Render free tier - export regularly)",
        "recent_events": evs[-50:],
        **({"emails": [{"ts": e[0], "email": e[1], "tier": e[2], "role": e[3]} for e in emails]} if include_emails else {}),
    }
