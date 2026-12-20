# MS-011 — StatementHonest: Bank Statement PDF → CSV / QuickBooks (QBO) / Xero with Balance Proof

$0, 48-hour demand-test tool. FastAPI + Uvicorn + pypdf (+ reportlab only as a fallback sample generator). SQLite telemetry.

## Render free-tier deploy settings
| Setting | Value |
|---|---|
| Runtime | Python 3 |
| Plan | **Free** |
| Root directory | `ms011-statementhonest` |
| Build command | `pip install -r requirements.txt` |
| Start command | `uvicorn app:app --host 0.0.0.0 --port $PORT` |
| Health check path | `/healthz` |
| Env (optional) | `METRICS_KEY` (default `ms011-metrics-2026`), `PUBLIC_BASE_URL` (default `https://statementhonest.onrender.com`), `DATA_DIR` (default `./data`), `VISITOR_SALT` |

## Local run
    python3 -m venv .venv && . .venv/bin/activate
    pip install -r requirements-dev.txt
    uvicorn app:app --host 0.0.0.0 --port 8000
    python -m pytest -q tests

## Endpoints
- `GET /` — converter UI (logs `page_view`)
- `GET /banks/{chase|td|rbc|bank-of-america|wells-fargo|bmo}` — bank-specific landing pages (logs `bank_page_view`)
- `POST /api/parse` — multipart `file` PDF, first 3 pages parsed in memory (logs `external_upload`, `balance_check_pass|fail`, `upload_error`)
- `POST /api/parse-sample` — parses `samples/sample_bank_statement.pdf` (logs `sample_run`)
- `GET /sample.pdf` — the sample statement PDF
- `POST /api/event` JSON `{"event": "format_preview"|"format_download", "format": "csv"|"qbo"|"xero"}`
- `POST /api/intent` JSON `{"tier": "single_5"|"pack_19"}` (logs `paid_intent_click`)
- `POST /api/email` JSON `{"email", "tier", "role"}` early-access waitlist (logs `email_capture`)
- `GET /api/metrics?key=<METRICS_KEY>` — counts, uniques, balance-check pass rate, demand-test scoring; `&include_emails=1` lists waitlist emails
- `GET /healthz`, `GET /robots.txt`, `GET /sitemap.xml`

## Parser
Positioned text from pypdf → visual lines → table header detection (Date / Description / Withdrawals|Debits / Deposits|Credits /
Amount / Balance) → column assignment by right edge → debit/credit decided by column, sign/parentheses, BofA-style section
heading, or running-balance delta. Balance proof: opening + credits − debits == closing (exact cents), plus per-row running
balance checks and comparison with printed deposit/withdrawal totals. For statements longer than 3 pages the preview proof
uses the last running balance shown on page 3. Image-only (scanned) PDFs are detected and reported, not guessed.

## Privacy
Uploaded PDFs are read into memory, parsed, and discarded; nothing from an upload is written to disk. SQLite stores only
event counts/metadata (file hash prefix, page counts, bank name) and waitlist emails.

## Telemetry caveat
Render free tier has an ephemeral disk: SQLite data is lost on redeploy/restart/spin-down. Export `/api/metrics` regularly
during the 48-hour window.

## Fixtures
`tests/generate_fixtures.py` regenerates Chase, TD, RBC, BofA, Wells Fargo, BMO, generic signed, 4-page, scanned and empty PDFs
(all fictional data). Tests regenerate them automatically.
