# MS-001 — Free ADA Title II PDF Accessibility Checker (WCAG 2.1 AA / PDF/UA)

$0, 48-hour demand-test tool. FastAPI + Uvicorn + pikepdf + pypdf. No paid dependencies.

## Render free-tier deploy settings
| Setting | Value |
|---|---|
| Runtime | Python 3 |
| Plan | **Free** |
| Root directory | `ms001-ada-pdf` (or repo root) |
| Build command | `pip install -r requirements.txt` |
| Start command | `uvicorn main:app --host 0.0.0.0 --port $PORT` |
| Health check path | `/healthz` |
| Env (optional) | `METRICS_KEY` (defaults to `ms001-metrics-2026` if unset), `DATA_DIR` (default `./data`), `VISITOR_SALT` |

`render.yaml` in this folder describes the same free web service.
Deploying needs the code in a Git repo connected to Render (a GitHub push) — not done yet.

## Local run
    python3 -m venv .venv && . .venv/bin/activate
    pip install -r requirements-dev.txt
    uvicorn main:app --host 0.0.0.0 --port 8000
    python -m pytest -q tests

## Endpoints
- `GET /` — checker UI (logs `page_view`)
- `POST /api/scan` — multipart `file` PDF upload, first 5 pages checked (logs `external_scan`)
- `POST /api/scan-sample` — scans `samples/sample_municipal_agenda.pdf` (logs `sample_run`)
- `GET /sample.pdf` — download the sample
- `POST /api/intent` JSON `{"tier": "batch_49" | "unlimited_149"}` (logs `paid_intent_click`)
- `POST /api/email` JSON `{"email": ..., "tier": ..., "org_type": ...}` (logs `email_capture`)
- `GET /api/metrics?key=<METRICS_KEY>` — counts, unique visitors, demand-test scoring; add `&include_emails=1` to list captured emails
- `GET /healthz` — 200 OK (never counted)

## Checks performed
Tagged PDF (`/MarkInfo /Marked`), structure tree (`/StructTreeRoot`), document `/Lang`, title + `/DisplayDocTitle`,
headings H1–H6 (incl. skipped levels, role-map aware), `/Figure` `/Alt` coverage, scanned/image-only pages,
form field `/TU` tooltips, bookmarks/outlines, page count. Score starts at 100; critical −30, serious −15,
moderate −7, minor −3. This is a structural pre-check, **not** a certified PDF/UA validator (veraPDF).

## Telemetry
Events are appended to `data/events.jsonl` and kept in memory (reloaded from disk on start). Captured emails
go to `data/emails.jsonl`; the event log only stores a hash. Bot/monitor user agents (incl. curl, empty UA)
and `/healthz` are not counted. Visitor IDs are salted hashes of IP + UA (no raw IPs stored).
**Render free tier has an ephemeral disk**: files are lost on redeploy/restart, and the free instance spins down
when idle. Export `/api/metrics` regularly during the 48-hour window.

## Fixtures
`make_fixtures.py` regenerates the sample and test PDFs (uses pikepdf only).
