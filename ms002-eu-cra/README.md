# MS-002 — EU Cyber Resilience Act (CRA) GitHub Repo Readiness Scanner

Free, $0 48-hour demand-test tool. Paste any **public** GitHub repository (`owner/repo` or URL) or click **Try sample repo** (`ossf/scorecard`) to get a 0–100 **CRA Annex I readiness score**, a gap checklist citing CRA clauses, a 24h ENISA reporting-readiness signal, and a downloadable JSON report.

Paid-intent CTAs (honest waitlist, no checkout): **$99/mo Pro (Automated SBOM + VEX + Annex I Technical File)** and **$249/mo Team**. Clicking logs `paid_intent_click` with the tier and opens an email-capture modal that logs `email_capture`.

> Readiness indicator only, based on publicly visible repository artifacts. Not legal advice or a compliance certification under Regulation (EU) 2024/2847.

## Stack
Python 3.11+ · FastAPI · Uvicorn · httpx. No paid dependencies, no database.

## Render free-tier web service
| Setting | Value |
|---|---|
| Runtime | Python 3 |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` |
| Health Check Path | `/healthz` |
| Instance type | **Free** |

Environment variables (all optional):
- `GITHUB_TOKEN` — raises the GitHub REST limit from 60/h (anonymous, per server IP) to 5,000/h. Each scan uses about 4–6 REST calls; file contents are read from raw.githubusercontent.com, which doesn't count against that limit. Without a token, heavy traffic can hit the rate limit; the app then returns a clear "rate limit reached, try again in N minutes" message.
- `METRICS_KEY` — key for `/api/metrics` (default fallback `ms002-metrics-2026`).
- `DATA_DIR` — where `events.jsonl` is written (default `./data`).
- `VISITOR_SALT` — salt for the hashed anonymous visitor id.

`render.yaml` is included for Blueprint deploys (plan: free).

## Endpoints
- `GET /` — scanner UI (logs `page_view`; obvious bots/health checkers skipped)
- `POST /api/scan` `{"repo": "owner/repo"}` or `{"sample": true}` — logs `external_scan` / `sample_run` (failures log `scan_error`)
- `POST /api/intent` `{"tier": "pro"|"team", "repo": "..."}` — logs `paid_intent_click`
- `POST /api/email` `{"email": "...", "tier": "..."}` — logs `email_capture` (hidden honeypot field drops bots)
- `GET /api/metrics?key=<METRICS_KEY>` — counters, unique visitors, intent clicks by tier, 48h criteria; add `&events=1` for recent events (emails masked to domain)
- `GET /healthz` — 200 OK, not counted

Telemetry is written as JSONL plus in-memory counters. **Render free instances have an ephemeral disk and spin down when idle**, so counters reset on restart/redeploy. Poll `/api/metrics` periodically (e.g. every few hours) and keep the snapshots.

## Scoring (100 points)
| Check | Pts | CRA reference |
|---|---:|---|
| SECURITY.md / vulnerability disclosure policy | 14 | Annex I Part II (5), (6) |
| Reporting contact / channel + response-time language | 8 | Annex I Part II (6); Art. 14 (24h ENISA early warning) |
| Dependency manifest | 8 | Annex I Part II (1) |
| Lockfile / pinned versions | 7 | Annex I Part II (1) |
| Machine-readable SBOM (CycloneDX/SPDX file or release asset; CI generation = partial) | 16 | Annex I Part II (1) |
| Dependabot / Renovate | 10 | Annex I Part II (2) |
| CI security testing (CodeQL, Trivy, Semgrep, OSSF Scorecard action, OSV-Scanner, dependency review, …) | 12 | Annex I Part II (3); Part I (2)(a) |
| LICENSE | 5 | Annex VII (technical documentation) |
| Releases / tags | 10 | Annex I Part II (7), (8); Part I (2)(c) |
| CHANGELOG / release notes | 10 | Annex I Part II (4), (8) |

Grades: ≥80 Strong · 55–79 Moderate · 30–54 Early stage · <30 Not ready.

## 48-hour test criteria (from moonshots.md)
- **Pass:** ≥30 GitHub repo scans OR ≥25 GitHub Action installs/stars, AND ≥5 clicks on the $99/mo Pro intent button.
- **Kill:** <15 repo scans OR <3 Pro-intent clicks.

## Local run & tests
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 10002
.venv/bin/python -m pytest -q          # includes one live scan of ossf/scorecard (skipped if GitHub rate-limits)
```
