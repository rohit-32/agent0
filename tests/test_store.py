from __future__ import annotations

import pytest

from agent0.store import Store


@pytest.fixture()
def store(tmp_path):
    s = Store(tmp_path / "agent0.db")
    yield s
    s.close()


def test_agent_versions_increment(store):
    assert store.put_agent("a", {"id": "a"}) == 1
    assert store.put_agent("a", {"id": "a", "prompt": "x"}) == 2
    assert store.get_agent("a")["version"] == 2
    assert len(store.list_agents()) == 1


def test_delete_agent_reports_miss(store):
    store.put_agent("a", {"id": "a"})
    assert store.delete_agent("a") is True
    assert store.delete_agent("a") is False


def test_tool_json_columns_roundtrip(store):
    store.put_tool("crm.upsert", "Upsert a contact", {"type": "object"}, "generated", "def run():\n    ...",
                   {"email": "a@b.io"})
    tool = store.get_tool("crm.upsert")
    assert tool["params"] == {"type": "object"}
    assert tool["example"] == {"email": "a@b.io"}
    assert tool["kind"] == "generated"


def test_run_lifecycle_and_frames(store):
    run_id = store.start_run("a", "chat", "hello", {"id": "a"})
    store.append_event(run_id, 0, "delta", {"text": "he"})
    store.append_event(run_id, 1, "delta", {"text": "llo"})
    store.append_event(run_id, 2, "done", {"output": "hello"})
    store.finish_run(run_id, "ok", "hello")

    run = store.get_run(run_id)
    assert run["status"] == "ok" and run["ended_at"] is not None
    frames = store.events(run_id)
    assert [f["seq"] for f in frames] == [0, 1, 2]
    assert frames[0]["payload"] == {"text": "he"}
    assert [f["event"] for f in store.events(run_id, after=0)] == ["delta", "done"]


def test_replaying_a_frame_does_not_duplicate(store):
    run_id = store.start_run("a", "api", "", {})
    store.append_event(run_id, 0, "delta", {"text": "x"})
    store.append_event(run_id, 0, "delta", {"text": "y"})
    assert store.events(run_id)[0]["payload"] == {"text": "y"}


def test_runs_filter_by_agent(store):
    store.start_run("a", "chat", "", {})
    store.start_run("b", "chat", "", {})
    assert len(store.list_runs("a")) == 1
    assert len(store.list_runs()) == 2


def test_secrets_are_listed_by_name_only(store):
    store.put_secret("CRM_TOKEN", "s3cret", scope="fetch")
    assert store.get_secret("CRM_TOKEN") == "s3cret"
    listed = store.list_secret_names()
    assert [s["name"] for s in listed] == ["CRM_TOKEN"]
    assert listed[0]["scope"] == "fetch"
    assert "value" not in listed[0]
    assert "s3cret" not in str(listed)


def test_api_key_lookup_by_hash(store):
    key_id = store.put_api_key("hash123", agent_id="a", label="ci")
    assert store.find_api_key("hash123")["id"] == key_id
    assert store.find_api_key("nope") is None
    assert store.delete_api_key(key_id) is True
