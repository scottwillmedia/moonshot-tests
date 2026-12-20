# MS-004 — EU Battery Passport Annex XIII Compliance Checker & Sample QR / JSON-LD Generator

Free, $0 demand-test tool for the EU Digital Battery Passport (Regulation (EU) 2023/1542, Article 77 + Annex XIII), mandatory from **18 February 2027** for LMT batteries, industrial batteries > 2 kWh and EV batteries.

Status: built and tested locally. **Not deployed.** Nothing has been posted anywhere.

## What it does
- Interactive **form** (fields grouped by Annex XIII access tier) and **Paste JSON** mode.
- 1-click **Load Sample EV / Industrial >2kWh Battery** (complete fictional EV sample, scores 100) plus a second button with a fictional industrial >2 kWh battery that has realistic gaps.
- Checks **48 Annex XIII fields** (47 for non-EV; the EV-only "capacity threshold for exhaustion" is skipped for LMT/industrial):
  - **Public (Annex XIII point 1 + Annex VI Part A):** category, manufacturer name/address/identifier, EU operator contact, model identifier, GTIN (length + check digit) and serial (GS1 AI 21 rules), place and date of manufacture, weight, chemistry, hazardous substances, critical raw materials, extinguishing agent, carbon footprint total + performance class + study link, due diligence report link, recycled content Co/Li/Ni/Pb, renewable content share, rated capacity, min/nominal/max voltage, power, expected lifetime + reference test, temperature range, warranty, round-trip efficiency (initial and at 50% cycle life), internal resistance, C-rate, separate collection symbol, EU declaration of conformity, waste-battery information.
  - **Legitimate interest (points 2 and 4):** detailed composition, spare parts sources, dismantling information, safety measures, individual battery status, state of health.
  - **Authorities (point 3):** compliance test report results.
  - Cross-field checks: voltage ordering, and industrial batteries whose Ah × V is ≤ 2 kWh.
- Outputs:
  1. **Annex XIII Readiness Score (0–100)**, weighted, with per-tier scores and a missing/invalid remediation checklist citing the legal reference for each field.
  2. **GS1 Digital Link QR code** (downloadable SVG + PNG) encoding [host]/01/[GTIN-14]/21/[serial]; scanning it opens a public passport page that shows only Annex XIII point 1 data. The GS1 canonical form https://id.gs1.org/01/... is shown too.
  3. **JSON-LD Digital Product Passport** download (application/ld+json), split into public / legitimate-interest / authority sections, with a missing-fields list.
- Paid-intent CTAs: **"$199/mo Hosted Battery Passports & Bulk QR API (No Enterprise Sales Call)"** (tier smb_199) and a secondary "Importer / OEM plan — $499/mo" (tier importer_499). A click logs paid_intent_click with the tier and opens an email-capture modal; submitting logs email_capture. The modal says plainly that nothing is charged and that we are measuring interest.

## Telemetry
- Structured JSON Lines at $DATA_DIR/events.jsonl (default ./data/events.jsonl) and the same events on stdout prefixed "EVENT " (visible in Render logs).
- Events: page_view, sample_run (demo sample data), external_scan (user-submitted form or JSON, i.e. a real checklist submission), plus paid_intent_click, email_capture, qr_download, jsonld_download, passport_view. /healthz is never counted.
- GET /api/metrics?key=<METRICS_KEY> (or header X-Metrics-Key) returns counters, paid clicks by tier, unique external payloads, captured emails and a criteria block with the moonshots.md pass/kill rules. Wrong or missing key → 403. Default key if METRICS_KEY is unset: ms004-metrics-2026.
- Open the site once with ?owner=1 in our own browser to tag our own traffic (owner: true on later events from that browser).
- Caveat: Render's free tier has an ephemeral disk and spins down when idle, so the JSONL file and in-memory results reset on restart. Stdout EVENT lines in the Render logs are the durable record; pull metrics/logs before any restart. Generated check results (needed for QR/JSON-LD downloads and passport pages) are also in memory only.

## Pass / kill criteria (from moonshots.md, MS-004 §6–7)
- **Pass:** ≥ 10 unique battery spec sheets or Annex XIII checklists submitted AND ≥ 3 clicks on the $199/mo button within 48 hours.
- **Kill:** (a) EU formally postpones Article 77 enforcement beyond 2027, (b) < 5 real battery spec uploads OR 0 paid-intent clicks after 48 h, or (c) < 2 paying customers within 30 days of launch.

## Run locally
    uv venv .venv                      # or: python3 -m venv .venv
    uv pip install --python .venv/bin/python -r requirements-dev.txt
    .venv/bin/uvicorn app:app --host 0.0.0.0 --port 8000
    .venv/bin/python -m pytest -q tests

## Deploy on Render (free tier, $0)
- Type: **Web Service**, runtime **Python**, instance type **Free**. No disk, no paid add-ons, no domain purchase.
- Root directory: this folder (or the repo subpath).
- **Build command:** pip install -r requirements.txt
- **Start command:** uvicorn app:app --host 0.0.0.0 --port $PORT
- Health check path: /healthz
- Optional env vars: METRICS_KEY (recommended: set a private key instead of the default), PUBLIC_BASE_URL (optional; by default the QR uses the request host, honouring X-Forwarded-Proto/Host).
- render.yaml in this folder describes the same free web service.

## Files
- app.py — FastAPI routes, telemetry, passport page
- checker.py — validation, scoring, GS1 Digital Link, QR (segno), JSON-LD
- annex13.py — Annex XIII field catalogue with tiers and legal references
- samples.py — fictional sample batteries
- static/ — UI (no external CDNs or fonts)
- tests/test_app.py — automated tests

## Honesty notes
- Field list checked against the regulation text on EUR-Lex (CELEX 32023R1542): Annex XIII points 1–4, Annex VI Part A, Articles 7, 13, 38, 74 and 77.
- The JSON-LD uses a descriptive bp: vocabulary that maps Annex XIII; it is **not** an official EU data model. The page says it is a readiness aid, not legal advice or a conformity assessment.
- Carbon footprint declaration timing differs by category under Article 7 (for LMT batteries the declaration applies later than Feb 2027); the checker still lists the Annex XIII 1(c) carbon footprint fields for all in-scope categories.
- Sample company names, GTINs and links are fictional.
