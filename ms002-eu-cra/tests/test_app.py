import base64
import json
import asyncio
import os
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["DATA_DIR"] = str(ROOT / "data" / "test")
os.environ.pop("METRICS_KEY", None)

from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402
from app.scanner import CHECKS, SAMPLE_REPO, ScanError, evaluate, parse_repo, scan  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIX / name).read_text())


def mock_client(fx, status_overrides=None):
    """Serve a fixture repo through an httpx.MockTransport."""
    status_overrides = status_overrides or {}

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        hdr = {"x-ratelimit-remaining": "55"}
        if "repo" in status_overrides and p.count("/") == 3:
            code, h = status_overrides["repo"]
            return httpx.Response(code, json={"message": "rate limit" if code in (403, 429) else "x"}, headers={**hdr, **h})
        if p.count("/") == 3:
            return httpx.Response(200, json=fx["meta"], headers=hdr)
        if "/git/trees/" in p:
            return httpx.Response(200, json={"tree": [{"path": x, "type": "blob"} for x in fx["paths"]], "truncated": False}, headers=hdr)
        if p.endswith("/releases"):
            return httpx.Response(200, json=fx["releases"], headers=hdr)
        if p.endswith("/tags"):
            return httpx.Response(200, json=fx["tags"], headers=hdr)
        if p.endswith("/community/profile"):
            return httpx.Response(200, json={"files": {"security": None}}, headers=hdr)
        if "/git/blobs/" in p:
            txt = fx["contents"].get(p.rsplit("/", 1)[1])
            if txt is None:
                return httpx.Response(404, json={}, headers=hdr)
            return httpx.Response(200, json={"encoding": "base64", "content": base64.b64encode(txt.encode()).decode()}, headers=hdr)
        if "/contents/" in p:
            path = p.split("/contents/", 1)[1]
            txt = fx["contents"].get(path)
            if txt is None:
                return httpx.Response(404, json={}, headers=hdr)
            return httpx.Response(200, json={"encoding": "base64", "content": base64.b64encode(txt.encode()).decode()}, headers=hdr)
        return httpx.Response(404, json={}, headers=hdr)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def clean_telemetry(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "EVENTS_FILE", tmp_path / "events.jsonl")
    main.telemetry = main.Telemetry()
    main._scan_times.clear()
    yield tmp_path


@pytest.fixture
def client():
    return TestClient(main.app, headers={"User-Agent": "Mozilla/5.0 test-browser"})


# ------------------------------------------------------------ unit
@pytest.mark.parametrize("raw,expected", [
    ("ossf/scorecard", ("ossf", "scorecard")),
    ("https://github.com/ossf/scorecard", ("ossf", "scorecard")),
    ("http://www.github.com/ossf/scorecard/", ("ossf", "scorecard")),
    ("github.com/ossf/scorecard.git", ("ossf", "scorecard")),
    ("https://github.com/ossf/scorecard/tree/main/docs", ("ossf", "scorecard")),
    ("https://github.com/ossf/scorecard?tab=readme", ("ossf", "scorecard")),
    ("git@github.com:ossf/scorecard.git", ("ossf", "scorecard")),
])
def test_parse_repo_ok(raw, expected):
    assert parse_repo(raw) == expected


@pytest.mark.parametrize("raw", ["", "justowner", "https://gitlab.com/", "bad owner/repo", "a/..", "../x"])
def test_parse_repo_bad(raw):
    with pytest.raises(ScanError):
        parse_repo(raw)


def test_weights_sum_100():
    assert sum(c["weight"] for c in CHECKS) == 100


def test_scoring_strong_fixture():
    asyncio.run(_test_scoring_strong_fixture())


async def _test_scoring_strong_fixture():
    async with mock_client(load("repo_strong.json")) as c:
        r = await scan("example/strong-product", client=c, token=None)
    by = {x["id"]: x for x in r["checks"]}
    assert r["score"] >= 90, r["score"]
    for cid in ("vuln_disclosure_policy", "sbom", "dependency_updates", "ci_security", "lockfile", "changelog"):
        assert by[cid]["status"] == "pass", (cid, by[cid])
    assert r["enisa_24h_readiness"] == "signals_present"
    assert all(x["clauses"] for x in r["checks"])


def test_scoring_weak_fixture():
    asyncio.run(_test_scoring_weak_fixture())


async def _test_scoring_weak_fixture():
    async with mock_client(load("repo_weak.json")) as c:
        r = await scan("https://github.com/example/weak-app", client=c, token=None)
    by = {x["id"]: x for x in r["checks"]}
    assert r["score"] <= 30, r["score"]
    for cid in ("vuln_disclosure_policy", "sbom", "dependency_updates", "release_hygiene", "changelog"):
        assert by[cid]["status"] == "fail", (cid, by[cid])
    assert by["dependency_manifest"]["status"] == "pass"
    assert by["ci_security"]["status"] == "partial"
    assert r["gaps"] and r["gaps"][0]["recommendation"]
    assert r["enisa_24h_readiness"] == "missing"
    json.dumps(r)  # serialisable report


def test_rate_limit_graceful():
    asyncio.run(_test_rate_limit_graceful())


async def _test_rate_limit_graceful():
    async with mock_client(load("repo_weak.json"), {"repo": (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "4102444800"})}) as c:
        with pytest.raises(ScanError) as ei:
            await scan("example/weak-app", client=c, token=None)
    assert ei.value.status == 429
    assert "rate limit" in ei.value.message.lower()


def test_not_found():
    asyncio.run(_test_not_found())


async def _test_not_found():
    async with mock_client(load("repo_weak.json"), {"repo": (404, {})}) as c:
        with pytest.raises(ScanError) as ei:
            await scan("example/nope", client=c, token=None)
    assert ei.value.status == 404


# ------------------------------------------------------------ endpoints
def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert main.telemetry.counters["page_view"] == 0  # health checks not counted


def test_index_page_view(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Try sample repo" in r.text and "$99/mo Pro" in r.text and "$249/mo" in r.text
    assert main.telemetry.counters["page_view"] == 1


def test_scan_endpoint_external_and_sample(client, monkeypatch):
    async def fake_scan(target, *a, **k):
        async with mock_client(load("repo_strong.json")) as c:
            return await scan("example/strong-product", client=c, token=None)
    monkeypatch.setattr(main, "scan", fake_scan)
    r = client.post("/api/scan", json={"repo": "https://github.com/example/strong-product"})
    assert r.status_code == 200 and r.json()["scan_type"] == "external"
    r = client.post("/api/scan", json={"sample": True})
    assert r.status_code == 200 and r.json()["scan_type"] == "sample"
    assert main.telemetry.counters["external_scan"] == 1
    assert main.telemetry.counters["sample_run"] == 1


def test_scan_endpoint_bad_input(client):
    r = client.post("/api/scan", json={"repo": "not a repo"})
    assert r.status_code == 400
    assert "error" in r.json()


def test_paid_intent_and_email(client, clean_telemetry):
    assert client.post("/api/intent", json={"tier": "pro", "repo": "a/b"}).json()["tier"] == "pro"
    assert client.post("/api/intent", json={"tier": "team"}).json()["tier"] == "team"
    assert client.post("/api/email", json={"email": "Dev@Example.com", "tier": "pro"}).status_code == 200
    bad = client.post("/api/email", json={"email": "not-an-email", "tier": "pro"})
    assert bad.status_code == 400
    c = main.telemetry.counters
    assert c["paid_intent_click"] == 2 and c["email_capture"] == 1
    assert main.telemetry.tiers["pro"] == 1 and main.telemetry.tiers["team"] == 1
    events = [json.loads(l) for l in (clean_telemetry / "events.jsonl").read_text().splitlines()]
    kinds = [e["event"] for e in events]
    assert kinds.count("paid_intent_click") == 2 and "email_capture" in kinds
    assert any(e.get("email") == "dev@example.com" for e in events)


def test_metrics_auth(client):
    assert client.get("/api/metrics").status_code == 401
    assert client.get("/api/metrics?key=wrong").status_code == 401
    client.post("/api/intent", json={"tier": "pro"})
    r = client.get("/api/metrics?key=ms002-metrics-2026")
    assert r.status_code == 200
    d = r.json()
    assert d["counters"]["paid_intent_click"] == 1
    assert d["paid_intent_by_tier"]["pro"] == 1
    assert "criteria_48h" in d


def test_metrics_custom_key(client, monkeypatch):
    monkeypatch.setenv("METRICS_KEY", "secret-x")
    assert client.get("/api/metrics?key=ms002-metrics-2026").status_code == 401
    assert client.get("/api/metrics?key=secret-x").status_code == 200


def test_metrics_events_mask_email(client):
    client.post("/api/email", json={"email": "person@example.org", "tier": "team"})
    d = client.get("/api/metrics?key=ms002-metrics-2026&events=1").json()
    assert all("person@" not in json.dumps(e) for e in d["recent_events"])


# ------------------------------------------------------------ real public repo (network)
@pytest.mark.skipif(os.environ.get("SKIP_NETWORK_TESTS") == "1", reason="network disabled")
def test_real_public_repo():
    asyncio.run(_test_real_public_repo())


async def _test_real_public_repo():
    try:
        r = await scan(SAMPLE_REPO)
    except ScanError as e:
        if e.status in (429, 502):
            pytest.skip(f"GitHub unavailable/rate-limited: {e.message}")
        raise
    assert r["repository"].lower() == SAMPLE_REPO
    assert 0 <= r["score"] <= 100
    assert len(r["checks"]) == len(CHECKS)
    by = {x["id"]: x for x in r["checks"]}
    assert by["vuln_disclosure_policy"]["status"] == "pass"
    assert by["ci_security"]["status"] == "pass"
    print("REAL", r["repository"], r["score"], r["grade"], r["github_api"])
