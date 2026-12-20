# MS-003: Stripe / Shopify → EN 16931 / XRechnung 3.0 Validator & 1-Cent VAT Rounding Fixer

$0, 48-hour demand-test tool (see `/home/box/setup_review/business_ideas_2026-12-19/moonshots.md`, MS-003).
Status: built and tested locally. **Not deployed.** Deploying and any external posting need Scotty's OK.

## What it does
- Accepts pasted **Stripe Invoice JSON** (including `invoice.finalized` event envelopes and a `{"seller": {...}, "invoice": {...}}` wrapper), **Shopify Order JSON** (raw or `{"seller": ..., "order": ...}`), or **EN 16931 / XRechnung UBL 2.1 Invoice XML**, plus a file picker.
- 1-click samples: *Load Broken Stripe Invoice with 1-Cent VAT Drift*, *Load Shopify DE B2B Order*, *Load Sample XRechnung 3.0 XML*.
- **Validation uses the official rules**, not a re-implementation: UBL 2.1 XML Schema (OASIS) + the KoSIT XRechnung 3.0.2 validator configuration (release 2026-08-31), i.e. the EN 16931 UBL Schematron and the XRechnung CIUS Schematron, executed with SaxonC (saxonche). Covers BT-1, BT-2, BT-5, BT-10 / BR-DE-15, seller contact BG-6 / BR-DE-2 (+ BR-DE-5/6/7), payment instructions BG-16 / BR-DE-1, BR-DE-16, totals BR-CO-10/-13/-14/-15/-16 and BR-CO-17. Extra format checks: EU VAT ID format (format only, no VIES lookup) and Leitweg-ID check digit.
- **1-cent VAT reconciliation:** recomputes each VAT category as taxable × rate rounded to 2 decimals (half-up) and compares with the declared VAT and gross. Reports the exact drift even when the official Schematron tolerates it (BR-CO-17 in the official Schematron allows up to 1.00 difference).
- **Fixer:** sets category VAT, BT-110, BT-112 to the EN 16931 values. If the amount the buyer was charged differs by ≤ 0.05, it keeps that amount and records the difference as BT-114 rounding (PayableRoundingAmount), per BR-CO-16. Outputs downloadable XRechnung 3.0.2 UBL 2.1 XML (CustomizationID `urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0`) plus a diff summary. For UBL input it edits in place and keeps the rest of the document. It never invents missing business data (buyer reference, seller contact, IBAN); it lists what the user must add.
- Paid-intent CTAs: "$49/mo Zero-Touch Stripe/Shopify Webhook API" (Starter) and "$149/mo Scale". Clearly labelled as not available yet; a click logs `paid_intent_click` with the tier and opens an email modal that logs `email_capture`.

Rule-ID note: the brief calls BR-DE-17 "payment means/terms". In XRechnung 3.0.2, BR-DE-17 restricts the invoice type code (BT-3); payment instructions are BR-DE-1 (BG-16). The UI checks and labels both correctly.

## Telemetry
- JSONL events in `data/events.jsonl` (override dir with `MS003_DATA_DIR`) plus in-memory counters: `page_view`, `sample_run` (sample buttons), `external_scan` (user-pasted/uploaded input), `paid_intent_click` (with tier), `email_capture`. `/healthz` is not counted.
- Visitor IDs are salted hashes of IP + user agent. Raw emails are kept only in `data/emails.jsonl`; the event log stores a hash.
- `GET /api/metrics?key=<METRICS_KEY>` (falls back to `ms003-metrics-2026` if `METRICS_KEY` is unset). Add `&include_emails=true` to list captured emails.
- **Caveat:** Render free tier has an ephemeral disk and spins down when idle, so JSONL files and counters reset on restart/redeploy. Scrape `/api/metrics` regularly during the 48-hour window (for example from a scheduled check), or count unique visitors from the persisted log while the instance stays up.

## 48-hour criteria (from moonshots.md)
- Pass: ≥25 real invoice JSON/XML validations AND ≥5 clicks on the $49/mo button.
- Kill: <15 validations OR <3 paid-intent clicks.
- Count `external_scan` as real validations; `sample_run` is tracked separately.

## Run locally
```bash
cd /home/box/cedarandcomet/moonshots/ms003-en16931
uv venv .venv && uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8033
.venv/bin/python -m pytest -q tests
```

## Render free tier
- Runtime: Python. Plan: **Free** (no paid instance, no domain).
- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Health check path: `/healthz`
- Optional env var: `METRICS_KEY` (set a private value).
- `render.yaml` is included. saxonche is ~100 MB installed; well within free-tier limits.
- Needs a Git repo (or Render's other supported source) to deploy. Creating that repo/service is a separate step that needs approval.

## Files
- `app/engine.py`: parsing, conversion, rounding, official validation, fixer
- `app/main.py`: FastAPI routes, telemetry
- `app/static/`: UI
- `samples/`: three sample inputs (XRechnung sample from the Apache-2.0 KoSIT xrechnung-testsuite, 01.01a)
- `schemas/`: UBL 2.1 XSDs, EN16931-UBL-validation.xsl, XRechnung-UBL-validation.xsl
- `tests/test_ms003.py`
