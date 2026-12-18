import importlib

from fastapi.testclient import TestClient


def test_api_flow(acme, monkeypatch):
    monkeypatch.setenv("ONBOARD_CUSTOMERS_DIR", str(acme.parent))
    import onboard_agent.api as api
    importlib.reload(api)
    c = TestClient(api.app)
    assert c.get("/health").json()["status"] == "ok"
    assert c.get("/customers").json() == ["acme_corp"]
    assert c.get("/customers/nope/spec").status_code == 404
    assert c.get("/customers/..%2F..%2Fetc/spec").status_code == 404
    r = c.post("/customers/acme_corp/propose", json={}).json()
    assert r["spec_version"] == 1 and r["needs_review"]
    assert c.post("/customers/acme_corp/approve", json={"reviewer": "m"}).status_code == 409
    assert c.post("/customers/acme_corp/approve", json={"reviewer": "m", "accept_needs_review": True}).status_code == 200
    run = c.post("/customers/acme_corp/run").json()
    assert run["status"] == "succeeded"
    assert c.get("/customers/acme_corp/report").json()["run_id"] == run["run_id"]
    assert "onboard-agent" in c.get("/").text
