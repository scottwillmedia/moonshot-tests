# MS-010 — ParcelClaim: Flat-Fee FedEx/UPS Refund Finder

$0, 48-hour demand-test tool. FastAPI + Uvicorn, standard-library CSV parsing, SQLite telemetry. No paid dependencies.

Upload a FedEx/UPS billing CSV (or try the sample December 2026 invoice) and get:
- late **guaranteed** express shipments still inside the 15-day filing window, with days left,
- holiday-adjusted FedEx commitments (A.M. commitments of 12 p.m. or earlier extended 90 minutes for deliveries
  **Nov 21, 2026 – Jan 4, 2027**, per the FedEx Money-Back Guarantee page; Standard Overnight is not extended),
- services whose guarantee is suspended (Ground, Home Delivery, FedEx 2Day, Express Saver, UPS 2nd Day Air, 3 Day Select) listed as excluded,
- duplicate-billed tracking numbers, voided-but-billed shipments, residential surcharges on commercial addresses,
- address-correction fees listed separately as "worth reviewing" (not counted in the recoverable total),
- copy-paste claim text per carrier for the FedEx/UPS billing dispute screens.

## Render free-tier deploy settings
| Setting | Value |
|---|---|
| Runtime | Python 3 |
| Plan | **Free** |
| Root directory | `ms010-parcelclaim` |
| Build command | `pip install -r requirements.txt` |
| Start command | `uvicorn app:app --host 0.0.0.0 --port $PORT` |
| Health check path | `/healthz` |
| Env (optional) | `METRICS_KEY` (defaults to `ms010-metrics-2026`), `PUBLIC_BASE_URL` (defaults to `https://parcelclaim-audit.onrender.com`), `DATA_DIR` (default `./data`), `VISITOR_SALT`, `AS_OF_DATE` (testing only) |

## Local run
    python3 -m venv .venv && . .venv/bin/activate
    pip install -r requirements-dev.txt
    python sample_data.py          # regenerate samples/sample_peak_dec_2026.csv
    uvicorn app:app --host 0.0.0.0 --port 8000
    python -m pytest -q tests

## Endpoints
- `GET /` — single-page UI (logs `page_view`)
- `POST /api/audit` — multipart `file` CSV upload (logs `csv_upload`; parse failures log `upload_error`)
- `POST /api/audit-sample` — audits the bundled sample (logs `sample_run`)
- `GET /sample.csv` — download the sample (logs `sample_download`)
- `POST /api/event` — JSON `{"event": "copy_claim_click", "carrier": ...}`, `{"event": "paid_intent_click", "tier": "audit_19" | "monthly_29" | "monthly_49"}` or `{"event": "sample_download"}`
- `POST /api/waitlist` — JSON `{"email": ..., "tier": ..., "shipments_per_month": ...}` (logs `email_capture`)
- `GET /api/metrics?key=<METRICS_KEY>` — counts, unique visitors, demand-test scoring; `&include_emails=1` lists captured emails
- `GET /healthz`, `GET /robots.txt`, `GET /sitemap.xml`

## Column detection
Recognises the FedEx Billing Online US layout (`Express or Ground Tracking ID`, `Service Type`, `Shipment Date`,
`POD Delivery Date`/`POD Delivery Time`, `Net Charge Amount`, `Transportation Charge Amount`, repeated
`Tracking ID Charge Description`/`Tracking ID Charge Amount` pairs), the UPS billing-data long layout (one row per
charge, `Charge Classification Code` = FRT/FSC/ACC, `Charge Description`, `Net Amount`), and common aliases
(`Tracking Number`, `Scheduled Delivery Date`, `Committed Delivery Time`, `Actual Delivery Date`, ...).
Carrier invoice exports usually do **not** include the committed delivery time; when committed/actual delivery
columns are missing the audit still runs duplicate and fee checks and shows a warning. UPS 250-column files
without a header row are not supported (clear error message).

## Filing windows
- FedEx: 15 calendar days from the invoice date (ship date if no invoice date). Deadline day counts as open (0 days left).
- UPS: generally 15 days from the scheduled delivery date.

## Privacy & telemetry
Uploaded CSVs are read into memory (multipart spool limit raised above the 10 MB upload cap) and discarded after
parsing; they are never written to disk. Telemetry lives in `data/metrics.sqlite3` and stores only counts and
summary numbers (shipments, recoverable total), plus emails the visitor chose to submit. Visitor IDs are salted
hashes of IP + UA. Bot/monitor user agents (including curl and headless Chrome) and `/healthz` are not counted.
**Render free tier has an ephemeral disk**: export `/api/metrics` regularly during the 48-hour window.

