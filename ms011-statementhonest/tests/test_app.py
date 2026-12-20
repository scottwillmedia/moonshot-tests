import csv
import io
import json
import os
import re
import sys
from decimal import Decimal

import pytest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "tests"))
FIX = os.path.join(BASE, "tests", "fixtures")
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

from generate_fixtures import build_all, statements  # noqa: E402
from parser import parse_statement, to_csv, to_qbo, to_xero_csv  # noqa: E402

BANK_FIXTURES = ["chase", "td", "rbc", "bofa", "wellsfargo", "bmo"]
EXPECTED_BANK = {"chase": "Chase", "td": "TD Canada Trust / TD Bank", "rbc": "RBC Royal Bank",
                 "bofa": "Bank of America", "wellsfargo": "Wells Fargo", "bmo": "BMO"}


@pytest.fixture(scope="session", autouse=True)
def fixtures():
    build_all(FIX)


def fixture(name):
    with open(os.path.join(FIX, name), "rb") as fh:
        return fh.read()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("METRICS_KEY", raising=False)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    sys.modules.pop("app", None)
    import app
    from fastapi.testclient import TestClient
    c = TestClient(app.app, headers={"User-Agent": BROWSER_UA})
    c.data_dir = tmp_path
    return c


def D(x):
    return Decimal(str(x))


# ------------------------------------------------------------------ accuracy
@pytest.mark.parametrize("name", BANK_FIXTURES)
def test_balance_check_passes_and_matches_truth(name):
    st = statements()[name]
    r = parse_statement(fixture(f"{name}.pdf"))
    assert r["ok"], r
    bc = r["balance_check"]
    assert bc["passed"] is True, bc
    assert bc["difference"] == "0.00"
    assert D(bc["opening"]) == st.opening
    assert D(bc["closing"]) == st.closing
    assert D(bc["credits"]) == st.credits
    assert D(bc["debits"]) == st.debits
    assert D(bc["opening"]) + D(bc["credits"]) - D(bc["debits"]) == D(bc["closing"])
    assert r["transaction_count"] == len(st.txns)
    assert bc["running_balance_rows_mismatched"] == 0


@pytest.mark.parametrize("name", BANK_FIXTURES)
def test_bank_detected_and_rows_match_truth(name):
    st = statements()[name]
    r = parse_statement(fixture(f"{name}.pdf"))
    assert r["bank"] == EXPECTED_BANK[name]
    assert r["currency"] == st.currency
    got = sorted((t["date"], t["debit"] or "0.00", t["credit"] or "0.00") for t in r["transactions"])
    exp = sorted((t.d.isoformat(), f"{t.debit:.2f}" if t.debit else "0.00", f"{t.credit:.2f}" if t.credit else "0.00")
                 for t in st.txns)
    norm = lambda rows: [(d, f"{D(a):.2f}", f"{D(b):.2f}") for d, a, b in rows]
    assert norm(got) == norm(exp)


def test_overall_accuracy_at_least_95_percent():
    names = BANK_FIXTURES + ["generic_signed"]
    passed = sum(1 for n in names if parse_statement(fixture(f"{n}.pdf"))["balance_check"]["passed"])
    accuracy = passed / len(names)
    print(f"\nBalance-check accuracy: {passed}/{len(names)} = {accuracy:.1%}")
    assert accuracy >= 0.95
    assert passed == len(names)  # 7/7 on the generated fixture set


def test_generic_signed_parentheses_layout():
    r = parse_statement(fixture("generic_signed.pdf"))
    assert r["ok"] and r["balance_check"]["passed"]
    assert any(t["debit"] for t in r["transactions"])


def test_multipage_rbc_and_wellsfargo_within_free_limit():
    for n in ("rbc", "wellsfargo"):
        r = parse_statement(fixture(f"{n}.pdf"))
        assert r["pages_total"] >= 2 and not r["truncated"]
        assert r["balance_check"]["passed"]


def test_rbc_multiline_descriptions_merged():
    r = parse_statement(fixture("rbc.pdf"))
    assert all("REF" in t["description"] for t in r["transactions"])


# ------------------------------------------------------------------ page limit
def test_three_page_free_limit_enforced():
    data = fixture("long4.pdf")
    full = parse_statement(data, max_pages=None)
    assert full["pages_total"] == 4 and full["transaction_count"] == len(statements()["long4"].txns)
    assert full["balance_check"]["passed"]
    prev = parse_statement(data)  # default free limit = 3
    assert prev["pages_total"] == 4 and prev["pages_parsed"] == 3 and prev["truncated"] is True
    assert prev["transaction_count"] < full["transaction_count"]
    assert all(t["page"] <= 3 for t in prev["transactions"])
    # preview proof uses the last running balance shown in the preview, and still reconciles
    assert prev["balance_check"]["closing_source"] == "last_running_balance_in_preview"
    assert prev["balance_check"]["passed"]


def test_api_enforces_three_page_limit(client):
    r = client.post("/api/parse", files={"file": ("long4.pdf", fixture("long4.pdf"), "application/pdf")})
    j = r.json()
    assert r.status_code == 200 and j["pages_parsed"] == 3 and j["truncated"] is True


# ------------------------------------------------------------------ exports
@pytest.mark.parametrize("name", BANK_FIXTURES)
def test_csv_export(name):
    r = parse_statement(fixture(f"{name}.pdf"))
    rows = list(csv.reader(io.StringIO(to_csv(r))))
    assert rows[0] == ["Date", "Description", "Debit", "Credit", "Amount", "Balance"]
    assert len(rows) - 1 == r["transaction_count"]
    for row in rows[1:]:
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", row[0])
        assert (row[2] == "") != (row[3] == "")


@pytest.mark.parametrize("name", BANK_FIXTURES)
def test_xero_csv_export(name):
    r = parse_statement(fixture(f"{name}.pdf"))
    rows = list(csv.reader(io.StringIO(to_xero_csv(r))))
    assert rows[0] == ["Date", "Amount", "Payee", "Description", "Reference"]
    assert len(rows) - 1 == r["transaction_count"]
    total = sum(D(row[1]) for row in rows[1:])
    bc = r["balance_check"]
    assert total == D(bc["credits"]) - D(bc["debits"])
    for row in rows[1:]:
        assert re.fullmatch(r"\d{2}/\d{2}/\d{4}", row[0])


@pytest.mark.parametrize("name", BANK_FIXTURES)
def test_qbo_ofx_export(name):
    r = parse_statement(fixture(f"{name}.pdf"))
    q = to_qbo(r)
    assert q.startswith("OFXHEADER:100\r\nDATA:OFXSGML\r\nVERSION:102")
    for tag in ("<OFX>", "<BANKMSGSRSV1>", "<STMTRS>", "<BANKTRANLIST>", "<LEDGERBAL>", "</OFX>"):
        assert tag in q
    assert f"<CURDEF>{r['currency']}" in q
    amts = [D(a) for a in re.findall(r"<TRNAMT>(-?\d+\.\d{2})", q)]
    assert len(amts) == r["transaction_count"]
    bc = r["balance_check"]
    assert sum(amts) == D(bc["credits"]) - D(bc["debits"])
    assert f"<BALAMT>{bc['closing']}" in q
    fitids = re.findall(r"<FITID>(\S+)", q)
    assert len(fitids) == len(set(fitids))
    for d in re.findall(r"<DTPOSTED>(\S+)", q):
        assert re.fullmatch(r"\d{14}", d)


def test_api_returns_all_exports(client):
    j = client.post("/api/parse", files={"file": ("td.pdf", fixture("td.pdf"), "application/pdf")}).json()
    assert set(j["exports"]) == {"csv", "qbo", "xero"}


# ------------------------------------------------------------------ bad inputs
def test_scanned_pdf_detected(client):
    r = parse_statement(fixture("scanned.pdf"))
    assert r["ok"] is False and r["code"] == "scanned_pdf"
    j = client.post("/api/parse", files={"file": ("scan.pdf", fixture("scanned.pdf"), "application/pdf")}).json()
    assert j["ok"] is False and "scan" in j["error"].lower()


def test_empty_pdf_handled(client):
    j = client.post("/api/parse", files={"file": ("empty.pdf", fixture("empty.pdf"), "application/pdf")}).json()
    assert j["ok"] is False and j["code"] in ("scanned_pdf", "no_transactions", "empty_pdf")


def test_non_pdf_and_corrupt_pdf(client):
    j = client.post("/api/parse", files={"file": ("x.pdf", b"hello world", "application/pdf")}).json()
    assert j["ok"] is False and j["code"] == "not_pdf"
    j = client.post("/api/parse", files={"file": ("x.pdf", b"%PDF-1.4 garbage garbage", "application/pdf")}).json()
    assert j["ok"] is False


def test_upload_not_written_to_disk(client):
    client.post("/api/parse", files={"file": ("chase.pdf", fixture("chase.pdf"), "application/pdf")})
    files = os.listdir(client.data_dir)
    assert all(f.startswith("metrics.sqlite3") for f in files), files
    db = open(os.path.join(client.data_dir, "metrics.sqlite3"), "rb").read()
    assert b"MORGAN ELLIS" not in db and b"STARBUCKS" not in db


# ------------------------------------------------------------------ pages / SEO
def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_index_seo_and_copy(client):
    r = client.get("/")
    assert r.status_code == 200
    t = r.text
    assert "<title>" in t and 'name="description"' in t and 'property="og:title"' in t
    assert '"SoftwareApplication"' in t and 'rel="canonical" href="https://statementhonest.onrender.com/"' in t
    assert "In-memory only — your PDF is parsed in RAM and immediately discarded, never stored on disk or sent to third-party AI." in t
    for bank in ("Chase", "TD Canada Trust", "RBC Royal Bank", "Bank of America", "Wells Fargo", "BMO"):
        assert bank in t
    assert "$5" in t and "$19" in t and "Zero subscription" in t or "zero subscription" in t
    assert "{{" not in t


@pytest.mark.parametrize("slug", ["chase", "td", "rbc", "bank-of-america", "wells-fargo", "bmo"])
def test_bank_pages(client, slug):
    r = client.get(f"/banks/{slug}")
    assert r.status_code == 200
    assert f'href="https://statementhonest.onrender.com/banks/{slug}"' in r.text
    assert "{{" not in r.text


def test_unknown_bank_404(client):
    assert client.get("/banks/nope").status_code == 404


def test_public_base_url_override(client, monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.test/")
    assert "https://example.test/sitemap.xml" in client.get("/robots.txt").text
    assert "<loc>https://example.test/</loc>" in client.get("/sitemap.xml").text


def test_robots_and_sitemap(client):
    r = client.get("/robots.txt")
    assert r.status_code == 200 and "Sitemap: https://statementhonest.onrender.com/sitemap.xml" in r.text
    s = client.get("/sitemap.xml")
    assert s.status_code == 200 and "xml" in s.headers["content-type"]
    for slug in ("chase", "td", "rbc", "bank-of-america", "wells-fargo", "bmo"):
        assert f"/banks/{slug}</loc>" in s.text


def test_sample_pdf_download_and_sample_run(client):
    r = client.get("/sample.pdf")
    assert r.status_code == 200 and r.content[:4] == b"%PDF" and r.headers["content-type"] == "application/pdf"
    j = client.post("/api/parse-sample").json()
    assert j["ok"] and j["source"] == "sample" and j["balance_check"]["passed"]


def test_static_assets(client):
    for p in ("/static/app.js", "/static/style.css"):
        assert client.get(p).status_code == 200


# ------------------------------------------------------------------ metrics
def test_metrics_requires_key(client):
    assert client.get("/api/metrics").status_code == 403
    assert client.get("/api/metrics?key=wrong").status_code == 403
    assert client.get("/api/metrics?key=ms011-metrics-2026").status_code == 200


def test_metrics_counts_everything(client):
    client.get("/")
    client.get("/banks/chase")
    client.post("/api/parse", files={"file": ("chase.pdf", fixture("chase.pdf"), "application/pdf")})
    client.post("/api/parse", files={"file": ("scan.pdf", fixture("scanned.pdf"), "application/pdf")})
    client.post("/api/parse-sample")
    for f in ("csv", "qbo", "xero"):
        assert client.post("/api/event", json={"event": "format_preview", "format": f}).status_code == 200
        assert client.post("/api/event", json={"event": "format_download", "format": f}).status_code == 200
    assert client.post("/api/event", json={"event": "format_preview", "format": "pdf"}).status_code == 400
    client.post("/api/intent", json={"tier": "single_5"})
    client.post("/api/intent", json={"tier": "pack_19"})
    assert client.post("/api/intent", json={"tier": "bogus"}).status_code == 400
    assert client.post("/api/email", json={"email": "Bookkeeper@Example.com", "tier": "pack_19"}).status_code == 200
    assert client.post("/api/email", json={"email": "not-an-email"}).status_code == 400
    m = client.get("/api/metrics?key=ms011-metrics-2026&include_emails=1").json()
    c = m["counts"]
    assert c["page_view"] == 1 and c["bank_page_view"] == 1
    assert c["external_upload"] == 2 and c["sample_run"] == 1
    assert c["balance_check_pass"] == 2 and c["balance_check_fail"] == 0
    assert c["upload_error"] == 1
    assert c["format_preview"] == 3 and c["format_download"] == 3
    assert m["format_downloads_by_format"] == {"csv": 1, "qbo": 1, "xero": 1}
    assert m["paid_intent_by_tier"] == {"single_5": 1, "pack_19": 1}
    assert c["email_capture"] == 1
    assert m["demand_test"]["external_uploads_total"] == 2
    assert m["emails"][0]["email"] == "bookkeeper@example.com"
    assert "emails" not in client.get("/api/metrics?key=ms011-metrics-2026").json()
    assert m["storage"].startswith("SQLite")


def test_bots_not_counted(client):
    client.get("/", headers={"User-Agent": "curl/8.0"})
    client.get("/healthz")
    m = client.get("/api/metrics?key=ms011-metrics-2026").json()
    assert m["counts"]["page_view"] == 0


def test_metrics_key_env_override(client, monkeypatch):
    monkeypatch.setenv("METRICS_KEY", "other-key")
    assert client.get("/api/metrics?key=ms011-metrics-2026").status_code == 403
    assert client.get("/api/metrics?key=other-key").status_code == 200


def test_mismatch_is_reported_with_exact_difference():
    """Remove one withdrawal row but keep the original printed balances: proof must fail with the exact gap."""
    import copy
    import generate_fixtures as gf
    original = statements()["td"]
    printed_closing, printed_debits = original.closing, original.debits
    st = copy.deepcopy(original)
    victim = next(t for t in st.txns if t.debit)
    st.txns.remove(victim)
    cls = gf.Statement
    saved = {k: cls.__dict__[k] for k in ("closing", "debits")}
    cls.closing = property(lambda self: printed_closing)
    cls.debits = property(lambda self: printed_debits)
    try:
        data = gf.render(st)
    finally:
        for k, v in saved.items():
            setattr(cls, k, v)
    r = parse_statement(data)
    assert r["ok"]
    bc = r["balance_check"]
    assert bc["passed"] is False and bc["status"] == "mismatch"
    assert D(bc["difference"]) == victim.debit
    assert r["flagged"]
