import json
from tools import kanban_tools as kt


def test_create_persists_reasoning_effort(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    out = json.loads(kt._handle_create({"title": "t", "assignee": "faixa-luna", "reasoning_effort": "low"}))
    tid = out["task_id"]
    with kt._board(None) as (kb, conn):
        assert kb.get_task(conn, tid).reasoning_effort == "low"


def test_create_rejects_bad_effort(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    out = json.loads(kt._handle_create({"title": "t", "assignee": "x", "reasoning_effort": "turbo"}))
    assert "reasoning_effort" in json.dumps(out)
