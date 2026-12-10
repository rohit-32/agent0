from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

from fastapi.testclient import TestClient  # noqa: E402

from agent0.api import Services, create_app  # noqa: E402
from agent0.config import Settings  # noqa: E402

CHAT = {"version": 1, "id": "greeter", "kind": "chat", "prompt": "Say hello.", "tools": []}

FLOW = {
    "version": 1, "id": "price-diff", "kind": "flow",
    "nodes": [
        {"id": "in", "type": "input", "payload": {"price": 29}},
        {"id": "cmp", "type": "code", "fn": "diff_price"},
        {"id": "out", "type": "output", "format": "text"},
    ],
    "edges": [["in", "cmp"], ["cmp", "out"]],
}


@pytest.fixture()
def client(tmp_path):
    settings = Settings(model="openai/gpt-4o-mini", db_path=tmp_path / "a.db", api_key="secret-key",
                        timeout_s=30, allow_generated_tools=True, chrome_path=None)
    app = create_app(Services(settings))
    with TestClient(app) as c:
        c.headers.update({"Authorization": "Bearer secret-key"})
        yield c


def sse_events(response):
    out = []
    for block in response.text.split("\n\n"):
        lines = block.strip().splitlines()
        if len(lines) >= 2 and lines[0].startswith("event:"):
            out.append((lines[0][7:].strip(), json.loads(lines[1][6:])))
    return out


def test_health_needs_no_auth(tmp_path):
    settings = Settings(model="openai/gpt-4o-mini", db_path=tmp_path / "a.db", api_key="k",
                        timeout_s=30, allow_generated_tools=True, chrome_path=None)
    with TestClient(create_app(Services(settings))) as c:
        assert c.get("/healthz").status_code == 200
        assert c.get("/v1/agents").status_code == 401


def test_wrong_token_is_rejected(client):
    assert client.get("/v1/agents", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/v1/agents", headers={"Authorization": ""}).status_code == 401


def test_status_reports_model_and_auth(client):
    body = client.get("/v1/status").json()
    assert body["model"]["default_model"] == "openai/gpt-4o-mini"
    assert body["auth"] is True


def test_agent_crud_and_validation(client):
    assert client.post("/v1/agents", json={"spec": CHAT}).json()["version"] == 1
    listed = client.get("/v1/agents").json()
    assert listed[0]["id"] == "greeter" and listed[0]["kind"] == "chat"

    bad = client.post("/v1/agents", json={"spec": {**CHAT, "prompt": ""}})
    assert bad.status_code == 422

    unknown_tool = client.post("/v1/agents", json={"spec": {**CHAT, "tools": ["nope"]}})
    assert unknown_tool.status_code == 422 and "unknown tools" in unknown_tool.json()["detail"]

    assert client.delete("/v1/agents/greeter").json() == {"deleted": True}
    assert client.get("/v1/agents/greeter").status_code == 404


def test_flow_run_returns_output_and_frames(client):
    client.post("/v1/tools", json={"name": "diff_price", "description": "d", "params": {},
                                   "source": 'def run(state: dict) -> str:\n    return f"{state[\'in\'][\'price\']}"\n',
                                   "example": {"state": {"in": {"price": 1}}}})
    client.post("/v1/agents", json={"spec": FLOW})
    res = client.post("/v1/agents/price-diff/runs", json={"input": {}})
    body = res.json()
    assert body["status"] == "ok" and body["output"] == "29"

    frames = sse_events(client.get(f"/v1/runs/{body['run_id']}/events"))
    names = [n for n, _ in frames]
    assert "node_start" in names and "node_end" in names and names[-1] == "done"


def test_replay_supports_after_cursor(client):
    client.post("/v1/tools", json={"name": "diff_price", "description": "d", "params": {},
                                   "source": "def run(state: dict) -> str:\n    return 'x'\n",
                                   "example": {"state": {}}})
    client.post("/v1/agents", json={"spec": FLOW})
    run_id = client.post("/v1/agents/price-diff/runs", json={"input": {}}).json()["run_id"]
    all_frames = sse_events(client.get(f"/v1/runs/{run_id}/events"))
    assert [p["seq"] for _, p in all_frames] == list(range(len(all_frames)))
    later = sse_events(client.get(f"/v1/runs/{run_id}/events", params={"after": 1}))
    assert [p["seq"] for _, p in later] == list(range(2, len(all_frames)))


def test_chat_agent_refuses_runs_and_flow_refuses_chat(client):
    client.post("/v1/agents", json={"spec": CHAT})
    client.post("/v1/tools", json={"name": "diff_price", "description": "d", "params": {},
                                   "source": "def run(state: dict) -> str:\n    return 'x'\n",
                                   "example": {"state": {}}})
    client.post("/v1/agents", json={"spec": FLOW})
    assert client.post("/v1/agents/greeter/runs", json={"input": {}}).status_code == 400
    assert client.post("/v1/agents/price-diff/chat", json={"message": "hi"}).status_code == 400


def test_empty_chat_message_is_rejected(client):
    client.post("/v1/agents", json={"spec": CHAT})
    assert client.post("/v1/agents/greeter/chat", json={"message": "   "}).status_code == 422


def test_tool_lifecycle(client):
    created = client.post("/v1/tools", json={
        "name": "crm.upsert", "description": "d",
        "params": {"type": "object", "properties": {"email": {"type": "string"}}, "required": ["email"]},
        "source": 'def run(email: str) -> str:\n    return "c_" + email\n', "example": {"email": "a@b.io"}})
    assert created.json() == {"name": "crm.upsert"}
    assert any(t["name"] == "crm.upsert" for t in client.get("/v1/tools").json())

    broken = client.post("/v1/tools", json={"name": "bad", "description": "d", "params": {},
                                            "source": "def run(:", "example": {}})
    assert broken.status_code == 422
    assert client.delete("/v1/tools/crm.upsert").json() == {"deleted": True}


def test_secrets_never_leak_their_value(client):
    client.post("/v1/secrets", json={"name": "CRM_TOKEN", "value": "s3cret", "scope": "fetch"})
    listed = client.get("/v1/secrets").json()
    assert listed[0]["name"] == "CRM_TOKEN"
    assert "value" not in listed[0] and "s3cret" not in json.dumps(listed)
    assert client.post("/v1/secrets", json={"name": "bad-name", "value": "x"}).status_code == 422
    assert client.delete("/v1/secrets/CRM_TOKEN").json() == {"deleted": True}


def test_api_key_issued_once_then_accepted(client):
    issued = client.post("/v1/api-keys", params={"label": "ci"}).json()
    assert issued["token"].startswith("ag_live_")
    assert client.get("/v1/agents", headers={"Authorization": f"Bearer {issued['token']}"}).status_code == 200
    listing = client.get("/v1/api-keys").json()
    assert issued["token"] not in json.dumps(listing)
    assert client.delete(f"/v1/api-keys/{issued['id']}").json() == {"deleted": True}


def test_builder_draft_and_save(client):
    session = "s_test"
    assert client.get(f"/v1/builder/{session}/draft").json()["can_save"] is False
    assert client.post(f"/v1/builder/{session}/save").status_code == 422
    assert client.delete(f"/v1/builder/{session}/draft").json()["spec"] is None


def test_webhook_starts_a_run(client):
    client.post("/v1/tools", json={"name": "diff_price", "description": "d", "params": {},
                                   "source": 'def run(state: dict) -> str:\n    return f"{state[\'in\'][\'price\']}"\n',
                                   "example": {"state": {"in": {"price": 1}}}})
    client.post("/v1/agents", json={"spec": FLOW})
    res = client.post("/v1/hooks/price-diff", json={"price": 41})
    assert res.status_code == 200 and res.json()["run_id"].startswith("run_")


def test_run_not_found(client):
    assert client.get("/v1/runs/run_missing").status_code == 404
    assert client.get("/v1/runs/run_missing/events").status_code == 404


def test_web_ui_served_from_api_when_dist_present(tmp_path):
    dist = tmp_path / "webdist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>agent0 ui</html>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (dist / "plan.html").write_text("<html>plan</html>")
    settings = Settings(model="openai/gpt-4o-mini", db_path=tmp_path / "a.db", api_key="secret-key",
                        timeout_s=30, allow_generated_tools=True, chrome_path=None, web_dir=dist)
    with TestClient(create_app(Services(settings))) as c:
        # UI shell and assets are public; the API behind them is not.
        root = c.get("/")
        assert root.status_code == 200 and "agent0 ui" in root.text
        assert c.get("/assets/app.js").status_code == 200
        assert "plan" in c.get("/plan.html").text
        assert c.get("/v1/agents").status_code == 401
        # SPA fallback serves the shell, but unknown API paths stay JSON 404s.
        assert "agent0 ui" in c.get("/some/spa/route").text
        missing = c.get("/v1/nope")
        assert missing.status_code == 404 and missing.json()["detail"]


def test_no_web_ui_without_dist(tmp_path):
    settings = Settings(model="openai/gpt-4o-mini", db_path=tmp_path / "a.db", api_key="",
                        timeout_s=30, allow_generated_tools=True, chrome_path=None,
                        web_dir=tmp_path / "does-not-exist")
    with TestClient(create_app(Services(settings))) as c:
        # Explicit dir is authoritative: UI off, API unaffected.
        assert c.get("/").status_code == 404
        assert c.get("/healthz").status_code == 200
        assert c.get("/v1/agents").status_code == 200
