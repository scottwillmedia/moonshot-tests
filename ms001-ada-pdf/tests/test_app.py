import json
import os
import sys

import pytest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
FIX = os.path.join(BASE, "tests", "fixtures")
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("METRICS_KEY", raising=False)
    for m in ("main",):
        sys.modules.pop(m, None)
    import main
    from fastapi.testclient import TestClient
    c = TestClient(main.app, headers={"User-Agent": BROWSER_UA})
    c.data_dir = tmp_path
    return c


def fixture(name):
    with open(os.path.join(FIX, name), "rb") as fh:
        return fh.read()


def by_id(report):
    return {c["id"]: c for c in report["checks"]}


def metrics(client, key="ms001-metrics-2026"):
    return client.get(f"/api/metrics?key={key}")


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_index_loads(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Try Sample Municipal Agenda PDF" in r.text
    assert "$49 Batch Remediation Pack" in r.text
    assert "$149/mo Unlimited Municipal Plan" in r.text


def test_compliant_tagged_pdf_passes(client):
    r = client.post("/api/scan", files={"file": ("compliant_tagged.pdf", fixture("compliant_tagged.pdf"), "application/pdf")})
    assert r.status_code == 200, r.text
    rep = r.json()
    c = by_id(rep)
    assert rep["summary"]["verdict"] == "pass"
    assert rep["summary"]["score"] == 100
    for k in ("tagged", "struct_tree", "lang", "title", "headings", "figures_alt", "scanned_pages", "bookmarks"):
        assert c[k]["status"] == "pass", (k, c[k])
    assert c["form_tu"]["status"] == "na"


def test_failing_untagged_pdf_fails(client):
    r = client.post("/api/scan", files={"file": ("failing_untagged.pdf", fixture("failing_untagged.pdf"), "application/pdf")})
    assert r.status_code == 200
    rep = r.json()
    c = by_id(rep)
    assert rep["summary"]["verdict"] == "fail"
    assert c["tagged"]["status"] == "fail"
    assert c["struct_tree"]["status"] == "fail"
    assert c["lang"]["status"] == "fail"
    assert c["title"]["status"] == "fail"
    assert c["figures_alt"]["status"] == "fail"
    assert c["scanned_pages"]["status"] == "fail"
    assert c["scanned_pages"]["image_only_pages"] == [2]
    assert rep["summary"]["score"] < 50


def test_tagged_but_missing_alt_and_tooltip(client):
    r = client.post("/api/scan", files={"file": ("t.pdf", fixture("tagged_missing_alt.pdf"), "application/pdf")})
    c = by_id(r.json())
    assert c["tagged"]["status"] == "pass"
    assert c["figures_alt"]["status"] == "fail"
    assert c["figures_alt"]["figures_missing_alt"] == 1
    assert c["form_tu"]["status"] == "fail"
    assert r.json()["summary"]["verdict"] == "fail"


def test_free_limit_first_five_pages(client):
    r = client.post("/api/scan", files={"file": ("seven.pdf", fixture("seven_pages.pdf"), "application/pdf")})
    p = r.json()["pages"]
    assert p["total"] == 7 and p["checked"] == 5 and p["truncated_to_free_limit"] is True


def test_rejects_non_pdf(client):
    r = client.post("/api/scan", files={"file": ("x.pdf", b"hello world, not a pdf", "application/pdf")})
    assert r.status_code == 400


def test_sample_run(client):
    s = client.get("/sample.pdf")
    assert s.status_code == 200 and s.content.startswith(b"%PDF")
    r = client.post("/api/scan-sample")
    assert r.status_code == 200
    rep = r.json()
    assert rep["source"] == "sample"
    assert rep["summary"]["verdict"] == "fail"
    c = by_id(rep)
    assert c["scanned_pages"]["image_only_pages"] == [3]
    assert c["form_tu"]["status"] == "fail"
    m = metrics(client).json()
    assert m["counts"]["sample_run"] == 1
    assert m["counts"]["external_scan"] == 0  # sample is not an external upload


def test_paid_intent_click_logging(client):
    assert client.post("/api/intent", json={"tier": "batch_49"}).status_code == 200
    assert client.post("/api/intent", json={"tier": "unlimited_149"}).status_code == 200
    assert client.post("/api/intent", json={"tier": "free_lol"}).status_code == 400
    m = metrics(client).json()
    assert m["counts"]["paid_intent_click"] == 2
    assert m["demand_test"]["paid_intent_by_tier"] == {"batch_49": 1, "unlimited_149": 1}


def test_email_capture(client):
    assert client.post("/api/email", json={"email": "not-an-email", "tier": "batch_49"}).status_code == 400
    r = client.post("/api/email", json={"email": "Clerk@Example.GOV", "tier": "batch_49", "org_type": "City"})
    assert r.status_code == 200
    m = metrics(client, ).json()
    assert m["counts"]["email_capture"] == 1
    # raw address is stored separately, hashed in the event log
    emails = [json.loads(l) for l in open(client.data_dir / "emails.jsonl")]
    assert emails[0]["email"] == "clerk@example.gov"
    events = open(client.data_dir / "events.jsonl").read()
    assert "clerk@example.gov" not in events
    assert "emails" not in m
    assert metrics_emails(client)[0]["tier"] == "batch_49"


def metrics_emails(client):
    return client.get("/api/metrics?key=ms001-metrics-2026&include_emails=1").json()["emails"]


def test_metrics_auth_and_jsonl_persistence(client):
    assert client.get("/api/metrics").status_code == 403
    assert client.get("/api/metrics?key=wrong").status_code == 403
    client.get("/")
    client.post("/api/scan", files={"file": ("f.pdf", fixture("failing_untagged.pdf"), "application/pdf")})
    r = metrics(client)
    assert r.status_code == 200
    m = r.json()
    assert m["counts"]["page_view"] == 1
    assert m["counts"]["external_scan"] == 1
    assert m["demand_test"]["unique_external_pdfs"] == 1
    lines = [json.loads(l) for l in open(client.data_dir / "events.jsonl")]
    assert [e["event"] for e in lines] == ["page_view", "external_scan"]


def test_metrics_custom_key(client, monkeypatch):
    monkeypatch.setenv("METRICS_KEY", "secret-key")
    assert client.get("/api/metrics?key=ms001-metrics-2026").status_code == 403
    assert client.get("/api/metrics?key=secret-key").status_code == 200


def test_bots_and_healthz_not_counted(client):
    from fastapi.testclient import TestClient
    import main
    bot = TestClient(main.app, headers={"User-Agent": "Googlebot/2.1"})
    bot.get("/")
    bot.post("/api/scan-sample")
    curl = TestClient(main.app, headers={"User-Agent": "curl/8.0"})
    curl.get("/")
    client.get("/healthz")
    client.get("/healthz")
    m = metrics(client).json()
    assert m["counts"]["page_view"] == 0
    assert m["counts"]["sample_run"] == 0
