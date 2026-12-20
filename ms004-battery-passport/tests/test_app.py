import io
import json
import os
import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["DATA_DIR"] = str(ROOT / "data" / "test")

import checker  # noqa: E402
from samples import SAMPLE_EV, SAMPLE_INDUSTRIAL_INCOMPLETE  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import importlib
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("METRICS_KEY", raising=False)
    import app as app_module
    importlib.reload(app_module)
    from fastapi.testclient import TestClient
    with TestClient(app_module.app) as c:
        c.app_module = app_module
        yield c


def metrics(client, key="ms004-metrics-2026"):
    r = client.get("/api/metrics", params={"key": key})
    assert r.status_code == 200
    return r.json()


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.text == "OK"


def test_index_serves_and_counts_page_view(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Annex XIII" in r.text
    assert "$199/mo Hosted Battery Passports &amp; Bulk QR API (No Enterprise Sales Call)" in r.text
    assert "Load Sample EV / Industrial &gt;2kWh Battery" in r.text
    assert metrics(client)["counters"]["page_view"] == 1


def test_healthz_not_counted(client):
    for _ in range(3):
        client.get("/healthz")
    assert sum(metrics(client)["counters"].values()) == 0


def test_complete_payload_scores_100():
    res = checker.check(SAMPLE_EV)
    assert res["score"] == 100
    assert res["checklist"] == []
    assert res["category"] == "EV"
    assert res["identifier_ready"] is True
    assert res["ready_for_feb_2027"] is True


def test_incomplete_payload_lists_gaps_by_tier():
    res = checker.check(SAMPLE_INDUSTRIAL_INCOMPLETE)
    assert 0 < res["score"] < 100
    assert res["category"] == "IND"
    missing = {c["key"] for c in res["checklist"]}
    for k in ["carbon_footprint_total", "carbon_footprint_performance_class", "eu_declaration_of_conformity",
              "due_diligence_report_url", "extinguishing_agent", "waste_battery_information",
              "compliance_test_reports", "detailed_composition"]:
        assert k in missing
    assert res["tiers"]["authorities"]["missing"]
    assert res["tiers"]["legitimate_interest"]["missing"]
    assert all(c["ref"] for c in res["checklist"])
    # EV-only field must not be required for industrial batteries
    assert "capacity_threshold_exhaustion_pct" not in {r["key"] for r in res["results"]}
    assert "capacity_threshold_exhaustion_pct" in {r["key"] for r in checker.check(SAMPLE_EV)["results"]}


def test_invalid_values_flagged():
    bad = dict(SAMPLE_EV)
    bad["gtin"] = "4260123456789"  # wrong check digit
    bad["carbon_footprint_performance_class"] = "Z"
    bad["due_diligence_report_url"] = "not a url"
    bad["recycled_content_cobalt_pct"] = 140
    bad["manufacturing_date"] = "someday"
    res = checker.check(bad)
    st = {r["key"]: r["status"] for r in res["results"]}
    for k in ["gtin", "carbon_footprint_performance_class", "due_diligence_report_url",
              "recycled_content_cobalt_pct", "manufacturing_date"]:
        assert st[k] == "invalid", k
    assert res["identifier_ready"] is False
    assert res["score"] < 100


def test_gtin_check_digit():
    assert checker.gtin_check_ok("4006381333931")
    assert checker.gtin_check_ok("4260123456788")
    assert not checker.gtin_check_ok("4260123456789")
    assert not checker.gtin_check_ok("12345")


def test_api_check_complete_and_incomplete(client):
    r = client.post("/api/check", json={"source": "form", "data": SAMPLE_EV})
    assert r.status_code == 200
    j = r.json()
    # SAMPLE_EV is the demo sample, so it is logged as sample_run
    assert j["score"] == 100
    assert j["qr"]["svg_url"].endswith(".svg")
    assert "/01/04260123456788/21/EV2026-000417" in j["passport_url"]
    assert j["gs1_canonical_digital_link"] == "https://id.gs1.org/01/04260123456788/21/EV2026-000417"

    user = dict(SAMPLE_INDUSTRIAL_INCOMPLETE, serial_number="USER-1")
    r = client.post("/api/check", json={"source": "json", "data": user})
    assert r.status_code == 200
    assert r.json()["score"] < 100
    m = metrics(client)
    assert m["counters"]["sample_run"] == 1
    assert m["counters"]["external_scan"] == 1
    assert m["unique_external_payloads"] == 1

    # same external payload again: counted, but unique stays 1
    client.post("/api/check", json={"source": "json", "data": user})
    m = metrics(client)
    assert m["counters"]["external_scan"] == 2
    assert m["unique_external_payloads"] == 1


def test_api_check_rejects_bad_body(client):
    r = client.post("/api/check", content=b"not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    r = client.post("/api/check", json=[1, 2, 3])
    assert r.status_code == 400


def test_qr_svg_and_png(client):
    j = client.post("/api/check", json={"source": "sample", "data": SAMPLE_EV}).json()
    cid = j["check_id"]
    svg = client.get(f"/api/qr/{cid}.svg?download=1")
    assert svg.status_code == 200
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert "attachment" in svg.headers["content-disposition"]
    root = ET.fromstring(svg.text)
    assert root.tag.endswith("svg")
    assert "<path" in svg.text

    png = client.get(f"/api/qr/{cid}.png?download=1")
    assert png.status_code == 200
    assert png.headers["content-type"] == "image/png"
    assert png.content[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack(">II", png.content[16:24])
    assert w == h and w > 100

    # The QR really encodes the passport URL: regenerate matrix and compare with segno directly
    import segno
    expected = segno.make(j["passport_url"], error="m", micro=False)
    buf = io.BytesIO()
    expected.save(buf, kind="png", scale=10, border=4)
    assert buf.getvalue() == png.content


def test_qr_decodes_to_digital_link(client):
    zxingcpp = pytest.importorskip("zxingcpp")
    Image = pytest.importorskip("PIL.Image")
    j = client.post("/api/check", json={"source": "sample", "data": SAMPLE_EV}).json()
    png = client.get(j["qr"]["png_url"]).content
    decoded = [b.text for b in zxingcpp.read_barcodes(Image.open(io.BytesIO(png)))]
    assert decoded == [j["passport_url"]]
    assert "/01/04260123456788/21/EV2026-000417" in decoded[0]


def test_qr_missing_identifier(client):
    data = {k: v for k, v in SAMPLE_EV.items() if k != "gtin"}
    data["serial_number"] = "X1"
    j = client.post("/api/check", json={"source": "form", "data": data}).json()
    assert j["qr"] is None
    assert client.get(f"/api/qr/{j['check_id']}.svg").status_code == 409


def test_jsonld_output(client):
    j = client.post("/api/check", json={"source": "sample", "data": SAMPLE_EV}).json()
    r = client.get(j["jsonld_url"])
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/ld+json")
    assert "attachment" in r.headers["content-disposition"]
    doc = json.loads(r.text)
    assert "@context" in doc and "@type" in doc and "@id" in doc
    assert doc["@id"] == j["passport_url"]
    pub = doc["bp:publicInformation"]
    assert pub["carbonFootprint"]["performanceClass"] == "B"
    assert pub["recycledContent"]["lithiumPercent"] == 4
    assert pub["euDeclarationOfConformity"]
    assert doc["bp:legitimateInterestInformation"]["detailedComposition"]
    assert doc["bp:authorityInformation"]["complianceTestReports"]
    assert doc["bp:missingFields"] == []

    j2 = client.post("/api/check", json={"source": "json", "data": dict(SAMPLE_INDUSTRIAL_INCOMPLETE, serial_number="U2")}).json()
    doc2 = json.loads(client.get(j2["jsonld_url"]).text)
    assert len(doc2["bp:missingFields"]) > 0


def test_public_passport_page(client):
    j = client.post("/api/check", json={"source": "sample", "data": SAMPLE_EV}).json()
    path = j["passport_url"].split("http://testserver")[-1]
    r = client.get(path)
    assert r.status_code == 200
    assert "PUBLIC VIEW" in r.text
    assert "detailed composition" not in r.text.lower() or "not shown" in r.text.lower()
    assert "Cathode NMC811" not in r.text  # legitimate-interest data is not public
    assert client.get("/01/00000000000000/21/none").status_code == 404


def test_paid_intent_click_logged(client):
    r = client.post("/api/event", json={"event": "paid_intent_click", "tier": "smb_199"})
    assert r.status_code == 200
    client.post("/api/event", json={"event": "paid_intent_click", "tier": "importer_499"})
    assert client.post("/api/event", json={"event": "page_view"}).status_code == 400
    m = metrics(client)
    assert m["counters"]["paid_intent_click"] == 2
    assert m["paid_intent_by_tier"] == {"smb_199": 1, "importer_499": 1}


def test_email_capture(client):
    r = client.post("/api/email", json={"email": "buyer@example.com", "tier": "smb_199", "company": "e-bike brand"})
    assert r.status_code == 200
    assert client.post("/api/email", json={"email": "not-an-email"}).status_code == 422
    m = metrics(client)
    assert m["counters"]["email_capture"] == 1
    assert m["unique_emails"] == 1
    assert m["emails"][0]["email"] == "buyer@example.com"


def test_metrics_requires_key(client, monkeypatch):
    assert client.get("/api/metrics").status_code == 403
    assert client.get("/api/metrics", params={"key": "wrong"}).status_code == 403
    assert client.get("/api/metrics", params={"key": "ms004-metrics-2026"}).status_code == 200
    monkeypatch.setenv("METRICS_KEY", "custom-key")
    assert client.get("/api/metrics", params={"key": "ms004-metrics-2026"}).status_code == 403
    assert client.get("/api/metrics", params={"key": "custom-key"}).status_code == 200
    assert client.get("/api/metrics", headers={"X-Metrics-Key": "custom-key"}).status_code == 200


def test_events_persisted_to_jsonl(client):
    client.get("/")
    client.post("/api/check", json={"source": "form", "data": dict(SAMPLE_EV, serial_number="PERSIST-1")})
    client.post("/api/event", json={"event": "paid_intent_click", "tier": "smb_199"})
    path = Path(client.app_module.EVENTS_FILE)
    lines = [json.loads(l) for l in path.read_text().splitlines()]
    assert [l["event"] for l in lines] == ["page_view", "external_scan", "paid_intent_click"]
    assert all("ts" in l for l in lines)

    # reload module -> counters restored from JSONL
    import importlib
    m1 = metrics(client)
    importlib.reload(client.app_module)
    from fastapi.testclient import TestClient
    with TestClient(client.app_module.app) as c2:
        m2 = c2.get("/api/metrics", params={"key": "ms004-metrics-2026"}).json()
    assert m2["counters"] == m1["counters"]


def test_owner_flag(client):
    client.get("/?owner=1")
    client.post("/api/event", json={"event": "paid_intent_click", "tier": "smb_199"})
    path = Path(client.app_module.EVENTS_FILE)
    lines = [json.loads(l) for l in path.read_text().splitlines()]
    assert all(l.get("owner") is True for l in lines)
