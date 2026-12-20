# CedarandComet — Free Compliance, Shipping & Bookkeeping Pre-Check Tools

Open-source, privacy-first browser tools built for rapid real-world utility (in-memory processing, zero signup required).

## Wave 3 — Evergreen Shipping & Bookkeeping Tools

| Tool | What it does | Live Free Tool | Subfolder |
|---|---|---|---|
| **ParcelClaim (`MS-010`)** | Audits FedEx & UPS billing CSVs for claimable late guaranteed express shipments (15-day window + holiday rules), duplicate billing, and fee errors, with copy-paste claim text | [parcelclaim-audit.onrender.com](https://parcelclaim-audit.onrender.com) | [`ms010-parcelclaim/`](./ms010-parcelclaim) |
| **StatementHonest (`MS-011`)** | Converts bank statement PDFs (Chase, TD, RBC, BofA, Wells Fargo, BMO, generic) to CSV, QuickBooks `.QBO` (OFX), and Xero CSV with a penny-exact balance proof (`Opening + Credits - Debits = Closing`) | [statementhonest.onrender.com](https://statementhonest.onrender.com) | [`ms011-statementhonest/`](./ms011-statementhonest) |

## Wave 1 — Regulatory Compliance Pre-Check Tools

| Tool | What it does | Live Free Tool | Subfolder |
|---|---|---|---|
| **ADA Title II PDF Checker (`MS-001`)** | Structural WCAG 2.1 AA / PDF/UA pre-check for municipal and public-sector PDFs (up to 5 pages free) | [ada-pdf-scanner.onrender.com](https://ada-pdf-scanner.onrender.com) | [`ms001-ada-pdf/`](./ms001-ada-pdf) |
| **EU CRA GitHub Readiness Scanner (`MS-002`)** | Scans any public `owner/repo` against EU Cyber Resilience Act Annex I & Article 14 readiness signals | [eu-cra-scanner.onrender.com](https://eu-cra-scanner.onrender.com) | [`ms002-eu-cra/`](./ms002-eu-cra) |
| **XRechnung 3.0 / EN 16931 Validator (`MS-003`)** | Validates UBL 2.1 / XRechnung 3.0.2 XML and auto-fixes the Stripe/Shopify 1-cent VAT rounding bug (`BR-CO-10/14/15`) | [xrechnung-validator-dalc.onrender.com](https://xrechnung-validator-dalc.onrender.com) | [`ms003-en16931/`](./ms003-en16931) |
| **EU Battery Passport Annex XIII Checker (`MS-004`)** | Validates JSON / JSON-LD payloads against EU Regulation 2023/1542 Annex XIII fields + public QR preview | [eu-battery-passport.onrender.com](https://eu-battery-passport.onrender.com) | [`ms004-battery-passport/`](./ms004-battery-passport) |

---

*Note: All tools are technical pre-check and conversion utilities, not legal or tax advice. Uploaded files are processed in memory and not stored on disk.*
