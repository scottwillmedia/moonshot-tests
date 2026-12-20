import json
import os
import tempfile
from pathlib import Path

os.environ["MS003_DATA_DIR"] = tempfile.mkdtemp(prefix="ms003-test-")
os.environ.pop("METRICS_KEY", None)

import pytest
from fastapi.testclient import TestClient
from lxml import etree

from app import engine
from app.main import app

BASE = Path(__file__).resolve().parent.parent
NS = engine.NS


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def load(name):
    return (BASE / "samples" / name).read_text(encoding="utf-8")


def post(client, content, sample=None):
    return client.post("/api/validate", json={"content": content, "sample": sample})


def text(xml, path):
    root = etree.fromstring(xml.encode())
    el = root.find(path, NS)
    return el.text if el is not None else None


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200


def test_index_serves_ui(client):
    r = client.get("/")
    assert r.status_code == 200
    for label in ["Load Broken Stripe Invoice with 1-Cent VAT Drift", "Load Shopify DE B2B Order",
                  "Load Sample XRechnung 3.0 XML", "$49/mo Zero-Touch Stripe/Shopify Webhook API", "$149/mo Scale"]:
        assert label in r.text


def test_stripe_one_cent_drift_detected_and_fixed(client):
    r = post(client, load("stripe_broken_1cent.json"), "stripe_broken")
    assert r.status_code == 200
    d = r.json()
    assert d["format"] == "stripe"
    assert d["rounding"]["one_cent_drift"] is True
    assert any(i["rule"] == "BR-CO-15" for i in d["rounding"]["issues"])
    assert d["before"]["valid"] is False
    assert "BR-CO-15" in {f["rule"] for f in d["before"]["findings"]}
    assert d["after"]["valid"] is True
    assert d["after"]["xsd_valid"] is True
    xml = d["after"]["xml"]
    assert text(xml, "cbc:CustomizationID") == engine.XR_CUSTOMIZATION
    assert text(xml, "cac:TaxTotal/cbc:TaxAmount") == "5.71"
    assert text(xml, "cac:LegalMonetaryTotal/cbc:TaxInclusiveAmount") == "35.74"
    assert text(xml, "cac:LegalMonetaryTotal/cbc:PayableRoundingAmount") == "-0.01"
    assert text(xml, "cac:LegalMonetaryTotal/cbc:PayableAmount") == "35.73"
    assert d["rounding_amount_applied"] == "-0.01"
    assert any("BT-114" in c["field"] for c in d["diff"])


def test_stripe_summed_line_vat_drift_detected():
    d = json.loads(load("stripe_broken_1cent.json"))
    d["invoice"]["tax"] = 570  # sum of per-line rounded VAT; totals internally consistent
    r = engine.process(json.dumps(d))
    assert r["rounding"]["vat_drift"] == "-0.01"
    assert r["rounding"]["one_cent_drift"] is True
    assert r["after"]["valid"] is True
    assert text(r["after"]["xml"], "cac:TaxTotal/cbc:TaxAmount") == "5.71"


def test_shopify_de_b2b_converts_to_valid_ubl(client):
    r = post(client, load("shopify_de_b2b_order.json"), "shopify_de_b2b")
    assert r.status_code == 200
    d = r.json()
    assert d["format"] == "shopify"
    xml = d["after"]["xml"]
    root = etree.fromstring(xml.encode())
    assert root.tag == "{urn:oasis:names:specification:ubl:schema:xsd:Invoice-2}Invoice"
    schema = etree.XMLSchema(etree.parse(str(BASE / "schemas/xsd/maindoc/UBL-Invoice-2.1.xsd")))
    assert schema.validate(root), schema.error_log
    v = engine.validate_ubl(xml.encode())
    assert v["valid"] is True, v["findings"]
    assert d["after"]["valid"] is True
    assert text(xml, "cbc:ID") == "#2048"
    assert text(xml, "cbc:BuyerReference") == "PO-2026-1187"
    assert text(xml, "cac:LegalMonetaryTotal/cbc:ChargeTotalAmount") == "29.00"
    assert text(xml, "cac:LegalMonetaryTotal/cbc:PayableAmount") == "435.90"


def test_sample_xrechnung_passes(client):
    d = post(client, load("xrechnung_3_sample.xml"), "xrechnung_sample").json()
    assert d["format"] == "ubl"
    assert d["before"]["valid"] is True
    assert d["after"]["valid"] is True


def test_br_de_rule_failures(client):
    d = json.loads(load("stripe_broken_1cent.json"))
    d["invoice"]["metadata"] = {}
    for k in ("contact_name", "phone", "email", "iban"):
        d["seller"].pop(k)
    res = post(client, json.dumps(d)).json()
    rules = {f["rule"] for f in res["after"]["findings"] if f["severity"] == "error"}
    assert {"BR-DE-15", "BR-DE-2", "BR-DE-1"} <= rules
    assert res["after"]["valid"] is False
    assert res["manual_fixes"]


def test_br_de_failures_in_ubl_input():
    root = etree.fromstring(load("xrechnung_3_sample.xml").encode())
    root.remove(root.find("cbc:BuyerReference", NS))
    sup = root.find("cac:AccountingSupplierParty/cac:Party", NS)
    sup.remove(sup.find("cac:Contact", NS))
    r = engine.process(etree.tostring(root).decode())
    rules = {f["rule"] for f in r["before"]["findings"] if f["severity"] == "error"}
    assert {"BR-DE-15", "BR-DE-2"} <= rules
    # fixer does not invent missing business data
    assert r["after"]["valid"] is False


def test_ubl_rounding_fix_in_place():
    root = etree.fromstring(load("xrechnung_3_sample.xml").encode())
    # 314.86 * 7% = 22.0402 -> 22.04; declare 22.05 and gross 336.91
    root.find("cac:TaxTotal/cbc:TaxAmount", NS).text = "22.05"
    root.find("cac:TaxTotal/cac:TaxSubtotal/cbc:TaxAmount", NS).text = "22.05"
    root.find("cac:LegalMonetaryTotal/cbc:TaxInclusiveAmount", NS).text = "336.91"
    root.find("cac:LegalMonetaryTotal/cbc:PayableAmount", NS).text = "336.91"
    r = engine.process(etree.tostring(root).decode())
    assert r["rounding"]["one_cent_drift"] is True
    assert r["after"]["valid"] is True
    assert text(r["after"]["xml"], "cac:TaxTotal/cbc:TaxAmount") == "22.04"
    assert text(r["after"]["xml"], "cac:LegalMonetaryTotal/cbc:PayableAmount") == "336.91"
    assert text(r["after"]["xml"], "cac:LegalMonetaryTotal/cbc:PayableRoundingAmount") == "0.01"
    # unrelated content preserved
    assert "Zeitschrift Inland" in r["after"]["xml"]


def test_bad_input_returns_400(client):
    assert post(client, "not json or xml").status_code == 400
    assert post(client, "{broken json").status_code == 400
    assert post(client, "<Invoice><unclosed>").status_code == 400


def test_telemetry_and_metrics(client):
    m0 = client.get("/api/metrics", params={"key": "ms003-metrics-2026"}).json()["counters"]
    client.get("/healthz")
    client.get("/healthz")
    client.get("/")
    post(client, load("shopify_de_b2b_order.json"), "shopify_de_b2b")
    post(client, load("shopify_de_b2b_order.json"))  # pasted by a visitor => external_scan
    assert client.post("/api/intent", json={"tier": "starter"}).status_code == 200
    assert client.post("/api/intent", json={"tier": "scale"}).status_code == 200
    assert client.post("/api/intent", json={"tier": "enterprise"}).status_code == 400
    assert client.post("/api/email", json={"email": "buyer@example.com", "tier": "starter"}).status_code == 200
    assert client.post("/api/email", json={"email": "not-an-email"}).status_code == 400

    assert client.get("/api/metrics").status_code == 403
    assert client.get("/api/metrics", params={"key": "wrong"}).status_code == 403
    m = client.get("/api/metrics", params={"key": "ms003-metrics-2026", "include_emails": "true"}).json()
    c = m["counters"]
    assert c["page_view"] == m0["page_view"] + 1
    assert c["sample_run"] == m0["sample_run"] + 1
    assert c["external_scan"] == m0["external_scan"] + 1
    assert c["paid_intent_click"] == m0["paid_intent_click"] + 2
    assert c["email_capture"] == m0["email_capture"] + 1
    assert m["paid_intent_by_tier"]["starter"] >= 1 and m["paid_intent_by_tier"]["scale"] >= 1
    assert any(e["email"] == "buyer@example.com" for e in m["emails"])

    events = [json.loads(l) for l in (Path(os.environ["MS003_DATA_DIR"]) / "events.jsonl").read_text().splitlines()]
    kinds = [e["event"] for e in events]
    assert "paid_intent_click" in kinds and "email_capture" in kinds
    assert not any("healthz" in json.dumps(e) for e in events)
    assert {e.get("tier") for e in events if e["event"] == "paid_intent_click"} >= {"starter", "scale"}
    # raw email only in the separate emails file, not in the event log
    assert "buyer@example.com" not in json.dumps(events)
