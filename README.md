# Free Compliance Diagnostic Tools (CedarandComet)

Four free, zero-signup web diagnostics built for upcoming 2026–2027 US & EU compliance deadlines.

## Live Tools

| Tool | Regulation / Standard | What It Does | Live URL |
| --- | --- | --- | --- |
| **ADA Title II PDF/UA Scanner** | ADA Title II / WCAG 2.1 AA / PDF-UA | Structural pre-check on up to 5 pages (tagged flag, structure tree, `/Lang`, `/Title`, headings `H1`–`H6`, figure `/Alt` text, scanned-image detection, form tooltips, bookmarks) + JSON report. | [ada-pdf-scanner.onrender.com](https://ada-pdf-scanner.onrender.com) |
| **EU CRA GitHub Readiness Scanner** | EU Cyber Resilience Act (Annex I + Art. 14) | Scans any public GitHub repo for `SECURITY.md`, dependency manifests & lockfiles, SBOMs, Dependabot/Renovate, CI security workflows, and release hygiene. Scored 0–100 with CRA clause mapping. | [eu-cra-scanner.onrender.com](https://eu-cra-scanner.onrender.com) |
| **EN 16931 / XRechnung 3.0 Validator & 1-Cent VAT Fixer** | EN 16931 / XRechnung 3.0.2 (DE B2B) | Validates Stripe Invoice JSON, Shopify Order JSON, or UBL 2.1 XML against official KoSIT XRechnung 3.0.2 + UBL 2.1 XSD rules, fixes 1-cent VAT rounding drift (`BR-CO-15`), and exports compliant XRechnung 3.0.2 UBL XML. | [xrechnung-validator-dalc.onrender.com](https://xrechnung-validator-dalc.onrender.com) |
| **EU Battery Passport Annex XIII Checker & QR Generator** | EU Battery Regulation (2023/1542) Annex XIII | Checks all 48 Annex XIII fields by access tier (Public / Legitimate Interest / Authorities), generates a real GS1 Digital Link QR code (SVG + PNG), and exports JSON-LD. | [eu-battery-passport.onrender.com](https://eu-battery-passport.onrender.com) |

## Repository Structure

- `ms001-ada-pdf/` — FastAPI + pikepdf + pypdf structural PDF/UA scanner
- `ms002-eu-cra/` — FastAPI + httpx GitHub public-repo CRA Annex I scanner
- `ms003-en16931/` — FastAPI + saxonche + lxml official KoSIT XRechnung 3.0.2 / EN 16931 validator & fixer
- `ms004-battery-passport/` — FastAPI + segno Annex XIII checker & GS1 Digital Link QR generator
