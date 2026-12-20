import csv
import io
import os
import sys
from datetime import date, time

import pytest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
AS_OF = date(2026, 12, 19)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AS_OF_DATE", "2026-12-19")
    monkeypatch.delenv("METRICS_KEY", raising=False)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    for m in ("app",):
        sys.modules.pop(m, None)
    import app
    from fastapi.testclient import TestClient
    c = TestClient(app.app, headers={"User-Agent": BROWSER_UA})
    c.data_dir = tmp_path
    return c


import audit  # noqa: E402
import sample_data  # noqa: E402


def make_csv(headers, rows, delim=","):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delim, lineterminator="\n")
    w.writerow(headers)
    w.writerows(rows)
    return buf.getvalue().encode()


def run(data, as_of=AS_OF):
    return audit.audit_csv(data, as_of)


def by_tracking(lst):
    out = {}
    for i in lst:
        out.setdefault(i["tracking"], []).append(i)
    return out


SAMPLE_HEADERS = sample_data.HEADERS


def srow(carrier="FedEx", inv="INV1", inv_date="12/17/2026", trk="770000000001", service="FedEx Priority Overnight",
         ship="12/16/2026", cd="12/17/2026", ct="10:30", ad="12/17/2026", at="13:30", transport="40.00", net="50.00",
         status="Delivered", addr="Commercial", d1="", a1="", d2="", a2=""):
    return [carrier, inv, inv_date, trk, service, ship, cd, ct, ad, at, transport, net, status, addr, d1, a1, d2, a2,
            "City", "ST"]


# ------------------------------------------------------------------ parsing
def test_sample_parses_and_detects_columns():
    rep = run(sample_data.sample_csv_bytes())
    assert rep["shipments"] == 21
    assert rep["rows"] == 23
    assert rep["carriers"] == ["FedEx", "UPS"]
    dc = rep["detected_columns"]
    for k in ("tracking", "service", "commit_date", "commit_time", "actual_date", "actual_time", "net", "transport"):
        assert k in dc


def test_fedex_native_layout_with_repeated_charge_pairs():
    headers = ["Bill to Account Number", "Invoice Date", "Invoice Number", "Express or Ground Tracking ID",
               "Transportation Charge Amount", "Net Charge Amount", "Service Type", "Shipment Date",
               "POD Delivery Date", "POD Delivery Time", "Recipient City",
               "Tracking ID Charge Description", "Tracking ID Charge Amount",
               "Tracking ID Charge Description", "Tracking ID Charge Amount",
               "Committed Delivery Date", "Committed Delivery Time", "Address Type"]
    rows = [
        ["123456789", "20261217", "290144512", "776000000001", "41.85", "52.30", "Priority Overnight", "20261216",
         "20261217", "1312", "Seattle", "Fuel Surcharge", "7.95", "Residential Delivery", "5.55", "20261217", "1030", "Commercial"],
        ["123456789", "20261217", "290144512", "776000000002", "38.20", "47.10", "Priority Overnight", "20261216",
         "20261217", "1142", "Portland", "Fuel Surcharge", "6.90", "", "", "20261217", "1030", "Commercial"],
    ]
    rep = run(make_csv(headers, rows))
    items = by_tracking(rep["items"])
    late = [i for i in items["776000000001"] if i["category"] == "late_guaranteed"]
    assert len(late) == 1
    assert late[0]["amount"] == 41.85  # transportation charge, not net
    assert any(i["subtype"] == "residential_on_commercial" for i in items["776000000001"])
    ex = by_tracking(rep["excluded"])
    assert ex["776000000002"][0]["subtype"] == "holiday_adjusted_on_time"
    assert late[0]["carrier"] == "FedEx"


def test_ups_long_format_charge_lines_are_not_duplicates():
    headers = ["Account Number", "Invoice Date", "Invoice Number", "Tracking Number", "Lead Shipment Number",
               "Transaction Date", "Charge Classification Code", "Charge Description", "Net Amount",
               "Scheduled Delivery Date", "Scheduled Delivery Time", "Actual Delivery Date", "Actual Delivery Time"]
    rows = [
        ["A1B2C3", "12/18/2026", "0000A1", "1Z999AA10123456711", "", "12/15/2026", "FRT", "Next Day Air", "48.90", "12/16/2026", "10:30", "12/16/2026", "14:36"],
        ["A1B2C3", "12/18/2026", "0000A1", "1Z999AA10123456711", "", "12/15/2026", "FSC", "Fuel Surcharge", "9.30", "", "", "", ""],
        ["A1B2C3", "12/18/2026", "0000A1", "1Z999AA10123456711", "", "12/15/2026", "ACC", "Residential Surcharge", "6.50", "", "", "", ""],
        ["A1B2C3", "12/18/2026", "0000A1", "1Z999AA10323456712", "", "12/15/2026", "FRT", "Ground Commercial", "15.30", "12/17/2026", "", "12/18/2026", "15:10"],
        ["A1B2C3", "12/18/2026", "0000A1", "1Z999AA10323456712", "", "12/15/2026", "FSC", "Fuel Surcharge", "2.90", "", "", "", ""],
    ]
    rep = run(make_csv(headers, rows))
    assert rep["shipments"] == 2
    assert rep["categories"]["duplicate"]["count"] == 0
    late = [i for i in rep["items"] if i["category"] == "late_guaranteed"]
    assert len(late) == 1 and late[0]["tracking"] == "1Z999AA10123456711"
    assert late[0]["carrier"] == "UPS" and late[0]["amount"] == 48.90
    assert late[0]["deadline"] == "2026-12-31"
    assert any(e["subtype"] == "service_not_guaranteed" for e in rep["excluded"])


def test_alias_headers_and_semicolon_and_bom():
    headers = ["Tracking No", "Carrier", "Service Level", "Promised Delivery Date", "Promised Delivery Time",
               "Delivery Date", "Delivery Time", "Billed Amount", "Invoice Date"]
    rows = [["1Z999AA10123456799", "UPS", "UPS Next Day Air", "12/16/2026", "10:30 AM", "12/16/2026", "2:15 PM", "$44.10", "12/18/2026"]]
    data = b"\xef\xbb\xbf" + make_csv(headers, rows, delim=";")
    rep = run(data)
    assert rep["items"][0]["category"] == "late_guaranteed"
    assert rep["items"][0]["amount"] == 44.10


def test_missing_tracking_column_is_rejected():
    with pytest.raises(audit.CsvError):
        run(make_csv(["Foo", "Bar"], [["1", "2"]]))


def test_file_without_delivery_columns_warns_but_finds_duplicates():
    headers = ["Express or Ground Tracking ID", "Service Type", "Invoice Date", "Net Charge Amount"]
    rows = [["776000000009", "Priority Overnight", "20261217", "30.00"],
            ["776000000009", "Priority Overnight", "20261217", "30.00"]]
    rep = run(make_csv(headers, rows))
    assert rep["warnings"]
    assert rep["categories"]["duplicate"]["count"] == 1
    assert rep["categories"]["duplicate"]["amount"] == 30.00


@pytest.mark.parametrize("v,expected", [("1030", time(10, 30)), ("10:30", time(10, 30)), ("2:15 PM", time(14, 15)),
                                        ("0800", time(8, 0)), ("12:05 AM", time(0, 5)), ("", None)])
def test_parse_time(v, expected):
    assert audit.parse_time(v) == expected


@pytest.mark.parametrize("v,expected", [("$1,234.50", 1234.5), ("(12.00)", -12.0), ("-3.25", -3.25), ("", None)])
def test_parse_money(v, expected):
    assert audit.parse_money(v) == expected


# ------------------------------------------------------------------ service coverage
@pytest.mark.parametrize("carrier,service,kind", [
    ("FedEx", "FedEx Priority Overnight", "guaranteed"),
    ("FedEx", "FedEx Standard Overnight", "guaranteed"),
    ("FedEx", "FedEx First Overnight", "guaranteed"),
    ("FedEx", "FedEx 2Day A.M.", "guaranteed"),
    ("FedEx", "FedEx 2Day", "suspended"),
    ("FedEx", "FedEx Express Saver", "suspended"),
    ("FedEx", "FedEx Ground", "suspended"),
    ("FedEx", "FedEx Home Delivery", "suspended"),
    ("FedEx", "FedEx International Priority", "guaranteed"),
    ("UPS", "UPS Next Day Air", "guaranteed"),
    ("UPS", "UPS Next Day Air Saver", "guaranteed"),
    ("UPS", "UPS 2nd Day Air A.M.", "guaranteed"),
    ("UPS", "UPS 2nd Day Air", "suspended"),
    ("UPS", "UPS Ground", "suspended"),
    ("UPS", "UPS 3 Day Select", "suspended"),
    ("UPS", "UPS Worldwide Express", "guaranteed"),
])
def test_service_classification(carrier, service, kind):
    assert audit.classify_service(carrier, service)[0] == kind


# ------------------------------------------------------------------ holiday rules
def test_holiday_extension_prevents_false_positive():
    rep = run(make_csv(SAMPLE_HEADERS, [srow(at="11:42")]))  # after 10:30, before 12:00
    assert rep["items"] == []
    assert rep["excluded"][0]["subtype"] == "holiday_adjusted_on_time"


def test_late_after_holiday_adjusted_commitment_is_claimable():
    rep = run(make_csv(SAMPLE_HEADERS, [srow(at="12:01")]))
    assert rep["items"][0]["category"] == "late_guaranteed"
    assert rep["items"][0]["adjusted_commitment"] == "2026-12-17T12:00"


def test_exactly_at_adjusted_commitment_is_on_time():
    rep = run(make_csv(SAMPLE_HEADERS, [srow(at="12:00")]))
    assert rep["items"] == []


def test_standard_overnight_not_extended():
    rep = run(make_csv(SAMPLE_HEADERS, [srow(service="FedEx Standard Overnight", ct="15:00", at="15:30")]))
    assert rep["items"][0]["category"] == "late_guaranteed"


def test_no_holiday_extension_outside_window():
    # delivered Nov 18, 2026: before the Nov 21 holiday period -> 10:45 is late; invoiced Nov 18 -> expired by Dec 19
    rep = run(make_csv(SAMPLE_HEADERS, [srow(inv_date="11/18/2026", ship="11/17/2026", cd="11/18/2026", ad="11/18/2026", at="10:45")]))
    assert rep["excluded"][0]["category"] == "expired"
    # same timing but evaluated while still in window
    rep2 = run(make_csv(SAMPLE_HEADERS, [srow(inv_date="11/18/2026", ship="11/17/2026", cd="11/18/2026", ad="11/18/2026", at="10:45")]),
               as_of=date(2026, 11, 20))
    assert rep2["items"][0]["category"] == "late_guaranteed"


def test_holiday_window_starts_nov_21():
    rep = run(make_csv(SAMPLE_HEADERS, [srow(inv_date="11/21/2026", ship="11/20/2026", cd="11/21/2026", ad="11/21/2026", at="11:00")]),
              as_of=date(2026, 11, 25))
    assert rep["items"] == []
    assert rep["excluded"][0]["subtype"] == "holiday_adjusted_on_time"


def test_ups_not_subject_to_fedex_holiday_extension():
    rep = run(make_csv(SAMPLE_HEADERS, [srow(carrier="UPS", trk="1Z999AA10123456721", service="UPS Next Day Air", at="11:00")]))
    assert rep["items"][0]["category"] == "late_guaranteed"


def test_ups_next_day_air_saver_evening_delivery_on_time():
    rep = run(make_csv(SAMPLE_HEADERS, [srow(carrier="UPS", trk="1Z999AA10123456722", service="UPS Next Day Air Saver",
                                             ct="15:00", at="20:30")]))
    assert rep["items"] == []


def test_ground_late_is_excluded_not_claimable():
    rep = run(make_csv(SAMPLE_HEADERS, [srow(service="FedEx Ground", ct="", cd="12/15/2026", ad="12/17/2026")]))
    assert rep["items"] == []
    assert rep["excluded"][0]["subtype"] == "service_not_guaranteed"


# ------------------------------------------------------------------ 15-day window
@pytest.mark.parametrize("inv_date,as_of,expect,days_left", [
    ("12/04/2026", date(2026, 12, 19), "late_guaranteed", 0),   # deadline Dec 19: last day
    ("12/03/2026", date(2026, 12, 19), "expired", None),        # deadline Dec 18: closed
    ("12/17/2026", date(2026, 12, 19), "late_guaranteed", 13),
    ("12/19/2026", date(2026, 12, 19), "late_guaranteed", 15),
])
def test_fedex_window_boundary(inv_date, as_of, expect, days_left):
    rep = run(make_csv(SAMPLE_HEADERS, [srow(inv_date=inv_date, at="13:30")]), as_of=as_of)
    if expect == "late_guaranteed":
        assert rep["items"][0]["category"] == "late_guaranteed"
        assert rep["items"][0]["days_left"] == days_left
    else:
        assert rep["items"] == []
        assert rep["excluded"][0]["category"] == "expired"


def test_ups_window_uses_scheduled_delivery_date():
    rows = [srow(carrier="UPS", trk="1Z999AA10123456731", service="UPS Next Day Air", inv_date="12/18/2026",
                 cd="12/04/2026", ad="12/04/2026", at="13:00")]
    rep = run(make_csv(SAMPLE_HEADERS, rows))
    assert rep["items"][0]["deadline"] == "2026-12-19" and rep["items"][0]["days_left"] == 0
    rows[0][6] = rows[0][8] = "12/03/2026"
    rep = run(make_csv(SAMPLE_HEADERS, rows))
    assert rep["items"] == [] and rep["excluded"][0]["category"] == "expired"


def test_urgency_summary():
    rep = run(sample_data.sample_csv_bytes())
    assert rep["urgency"]["soonest_days_left"] == 1
    assert rep["urgency"]["claims_due_within_3_days"] == 1


# ------------------------------------------------------------------ duplicates and fees
def test_sample_duplicates_and_fee_errors():
    rep = run(sample_data.sample_csv_bytes())
    dups = {i["tracking"]: i for i in rep["items"] if i["category"] == "duplicate"}
    assert set(dups) == {"776123450088", "1Z999AA10123456706"}
    assert dups["776123450088"]["amount"] == 56.75
    fees = {i["tracking"]: i for i in rep["items"] if i["category"] == "fee_error"}
    assert fees["776123450099"]["subtype"] == "voided_billed"
    assert fees["1Z999AA10323456708"]["subtype"] == "voided_billed"
    assert fees["776123450110"]["subtype"] == "residential_on_commercial"
    assert any(r["subtype"] == "address_correction" for r in rep["review"])
    assert rep["categories"]["expired_excluded"]["count"] == 8
    assert rep["recoverable_total"] == round(sum(i["amount"] for i in rep["items"]), 2)
    assert rep["recoverable_total"] == 389.40


def test_voided_with_zero_net_is_not_flagged():
    rows = [srow(status="Voided", net="0.00", transport="0.00", cd="", ad="")]
    rep = run(make_csv(SAMPLE_HEADERS, rows))
    assert rep["items"] == []


def test_residential_surcharge_on_residential_is_fine():
    rows = [srow(addr="Residential", at="09:00", d1="Residential Delivery", a1="5.55")]
    rep = run(make_csv(SAMPLE_HEADERS, rows))
    assert not any(i["category"] == "fee_error" for i in rep["items"])


# ------------------------------------------------------------------ claim text
def test_claim_text_generation():
    rep = run(sample_data.sample_csv_bytes())
    fx = rep["claim_text"]["FedEx"]
    up = rep["claim_text"]["UPS"]
    assert "Money-Back Guarantee" in fx and "FedEx Billing Online" in fx
    assert "776123450011" in fx and "776123450088" in fx and "776123450099" in fx
    assert "Total requested credit: $231.45" in fx
    assert "Guaranteed Service Refund" in up and "1Z999AA10123456701" in up
    assert "776123450022" not in fx  # holiday on-time shipment is not claimed
    assert "776123450055" not in fx  # expired
    assert rep["claim_text_all"].startswith("FedEx")


# ------------------------------------------------------------------ HTTP endpoints
def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_index_seo(client):
    r = client.get("/")
    assert r.status_code == 200
    t = r.text
    assert "<title>FedEx &amp; UPS Late Delivery Refund Finder" in t
    assert 'name="description"' in t and 'property="og:title"' in t
    assert '"@type": "SoftwareApplication"' in t
    assert 'rel="canonical" href="https://parcelclaim-audit.onrender.com/"' in t
    assert "in memory only" in t
    assert "$19" in t and "$29" in t and "$49" in t
    assert "{{BASE_URL}}" not in t


def test_public_base_url_override(client, monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.test/")
    assert "https://example.test/sitemap.xml" in client.get("/robots.txt").text
    assert "<loc>https://example.test/</loc>" in client.get("/sitemap.xml").text
    assert 'href="https://example.test/"' in client.get("/").text


def test_robots(client):
    r = client.get("/robots.txt")
    assert r.status_code == 200
    assert "Sitemap: https://parcelclaim-audit.onrender.com/sitemap.xml" in r.text
    assert "Disallow: /api/" in r.text


def test_sitemap(client):
    r = client.get("/sitemap.xml")
    assert r.status_code == 200
    assert "xml" in r.headers["content-type"]
    assert "<loc>https://parcelclaim-audit.onrender.com/</loc>" in r.text


def test_sample_download(client):
    r = client.get("/sample.csv")
    assert r.status_code == 200
    assert r.text.startswith("Carrier,Invoice Number")


def test_static_assets(client):
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/style.css").status_code == 200


def test_upload_audit_and_no_csv_stored(client):
    data = sample_data.sample_csv_bytes()
    r = client.post("/api/audit", files={"file": ("invoice.csv", data, "text/csv")})
    assert r.status_code == 200, r.text
    assert r.json()["recoverable_total"] == 389.40
    files = sorted(os.listdir(client.data_dir))
    assert files == ["metrics.sqlite3"]
    with open(client.data_dir / "metrics.sqlite3", "rb") as fh:
        blob = fh.read()
    assert b"776123450011" not in blob  # no CSV content in telemetry


def test_upload_sample_endpoint(client):
    r = client.post("/api/audit-sample")
    assert r.status_code == 200
    assert r.json()["source"] == "sample"


def test_bad_upload(client):
    r = client.post("/api/audit", files={"file": ("x.csv", b"a,b\n1,2\n", "text/csv")})
    assert r.status_code == 400
    r = client.post("/api/audit", files={"file": ("invoice.pdf", b"%PDF-1.4", "application/pdf")})
    assert r.status_code == 400 and "CSV" in r.json()["detail"]


def metrics(client, key="ms010-metrics-2026", **params):
    q = "&".join(f"{k}={v}" for k, v in params.items())
    return client.get(f"/api/metrics?key={key}" + (f"&{q}" if q else ""))


def test_metrics_requires_key(client):
    assert client.get("/api/metrics").status_code == 403
    assert metrics(client, key="wrong").status_code == 403
    assert metrics(client).status_code == 200


def test_metrics_key_env_override(client, monkeypatch):
    monkeypatch.setenv("METRICS_KEY", "other-key")
    assert metrics(client).status_code == 403
    assert metrics(client, key="other-key").status_code == 200


def test_metrics_telemetry_flow(client):
    client.get("/?utm_source=devto")
    client.get("/healthz")
    client.post("/api/audit-sample")
    client.post("/api/audit", files={"file": ("invoice.csv", sample_data.sample_csv_bytes(), "text/csv")})
    assert client.post("/api/event", json={"event": "copy_claim_click", "carrier": "FedEx", "source": "sample"}).status_code == 200
    for tier in ("audit_19", "monthly_29", "monthly_49", "monthly_29"):
        assert client.post("/api/event", json={"event": "paid_intent_click", "tier": tier}).status_code == 200
    assert client.post("/api/event", json={"event": "paid_intent_click", "tier": "bogus"}).status_code == 400
    assert client.post("/api/event", json={"event": "page_view"}).status_code == 400
    assert client.post("/api/waitlist", json={"email": "Shipper@Example.com", "tier": "monthly_29"}).status_code == 200
    assert client.post("/api/waitlist", json={"email": "not-an-email"}).status_code == 400
    m = metrics(client, include_emails=1).json()
    c = m["counts"]
    assert c["page_view"] == 1
    assert c["sample_run"] == 1
    assert c["csv_upload"] == 1
    assert c["copy_claim_click"] == 1
    assert c["paid_intent_click"] == 4
    assert c["email_capture"] == 1
    d = m["demand_test"]
    assert d["external_csv_uploads_total"] == 1
    assert d["paid_intent_by_tier"] == {"audit_19": 1, "monthly_29": 2, "monthly_49": 1}
    assert d["email_captures"] == 1
    assert d["median_recoverable_per_upload"] == 389.40
    assert m["page_views_by_source"] == {"devto": 1}
    assert m["emails"][0]["email"] == "shipper@example.com"
    assert "emails" not in metrics(client).json()


def test_bots_not_counted(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    sys.modules.pop("app", None)
    import app
    from fastapi.testclient import TestClient
    c = TestClient(app.app, headers={"User-Agent": "curl/8.0"})
    c.get("/")
    assert metrics(c).json()["counts"]["page_view"] == 0

