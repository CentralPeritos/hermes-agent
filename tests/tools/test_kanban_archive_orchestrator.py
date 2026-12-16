"""Orchestrator archive/unlink are audited and backed up; worker and delegated contexts stay fenced."""
import json
from pathlib import Path

import pytest


@pytest.fixture
def board(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.delenv("HERMES_DELEGATED_CHILD_CONTEXT", raising=False)
    monkeypatch.delenv("HERMES_PROFILE", raising=False)
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from tools import kanban_tools as kt
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    monkeypatch.setattr(kt, "_profile_has_kanban_toolset", lambda: True)
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="duplicate notice", assignee="default")
        kb.block_task(conn, tid, reason="prior wait")
    return kb, kbc, kt, tid


def test_origin_archive_records_reason_and_native_event(board):
    kb, kbc, kt, tid = board
    result = json.loads(kt._handle_archive({"task_id": tid, "reason": "case and alert reconciled"}))
    assert result["ok"] and result["status"] == "archived"
    with kbc.connect() as conn:
        assert kb.get_task(conn, tid).status == "archived"
        assert any(e.kind == "archived" and e.payload == {"actor": "default", "reason": "case and alert reconciled"} for e in kb.list_events(conn, tid))
    again = json.loads(kt._handle_archive({"task_id": tid, "reason": "retry"}))
    assert "error" in again


@pytest.mark.parametrize("env_key,value", [
    ("HERMES_KANBAN_TASK", "t_foreign"),
    ("HERMES_DELEGATED_CHILD_CONTEXT", "1"),
    ("HERMES_PROFILE", "duda"),
])
def test_non_origin_context_cannot_archive(board, monkeypatch, env_key, value):
    kb, kbc, kt, tid = board
    monkeypatch.setenv(env_key, value)
    result = json.loads(kt._handle_archive({"task_id": tid, "reason": "not authorized"}))
    assert "error" in result
    with kbc.connect() as conn:
        assert kb.get_task(conn, tid).status == "blocked"
        assert not kb.list_comments(conn, tid)


def test_archive_refuses_dependent_children(board):
    kb, kbc, kt, tid = board
    with kbc.connect() as conn:
        kb.create_task(conn, title="real work", assignee="default", parents=[tid])
    result = json.loads(kt._handle_archive({"task_id": tid, "reason": "not safe"}))
    assert "error" in result
    with kbc.connect() as conn:
        assert kb.get_task(conn, tid).status == "blocked"


def test_delegated_context_and_missing_reason_do_not_mutate(board):
    from agent.delegation_context import delegated_child_context
    kb, kbc, kt, tid = board
    with delegated_child_context():
        refused = json.loads(kt._handle_archive({"task_id": tid, "reason": "inherited"}))
    missing = json.loads(kt._handle_archive({"task_id": tid, "reason": " "}))
    assert "error" in refused and "error" in missing
    with kbc.connect() as conn:
        assert kb.get_task(conn, tid).status == "blocked"
        assert not any(e.kind == "archived" for e in kb.list_events(conn, tid))


def test_archive_via_registry(board):
    from model_tools import handle_function_call
    kb, kbc, _kt, tid = board
    result = json.loads(handle_function_call("kanban_archive", {"task_id": tid, "reason": "verified duplicate"}))
    assert result["status"] == "archived"
    with kbc.connect() as conn:
        assert kb.get_task(conn, tid).status == "archived"



def test_archive_writes_audit_backup_and_comment(board, monkeypatch):
    kb, kbc, kt, tid = board
    monkeypatch.setenv("HERMES_PROFILE", "guilherme")
    result = json.loads(kt._handle_archive({"task_id": tid, "reason": "reaviso duplicado"}))
    assert result["ok"] and result["actor"] == "guilherme"
    audit = (kb.kanban_home() / "audit" / "kanban-admin.jsonl").read_text().strip().splitlines()
    line = json.loads(audit[-1])
    assert line["action"] == "archive" and line["actor"] == "guilherme"
    assert line["task_id"] == tid and line["reason"] == "reaviso duplicado" and line["at"]
    backup = json.loads(Path(result["backup"]).read_text())
    assert backup["task"]["status"] == "blocked"
    with kbc.connect() as conn:
        assert any("kanban_archive" in c.body for c in kb.list_comments(conn, tid))


def test_unlink_removes_edge_audits_and_regates(board, monkeypatch):
    kb, kbc, kt, tid = board
    monkeypatch.setenv("HERMES_PROFILE", "guilherme")
    with kbc.connect() as conn:
        child = kb.create_task(conn, title="child", assignee="default", parents=[tid])
        other = kb.create_task(conn, title="other", assignee="default", parents=[tid])
    result = json.loads(kt._handle_unlink({"parent_id": tid, "child_id": child, "reason": "vinculo indevido"}))
    assert result["ok"], result
    with kbc.connect() as conn:
        assert kb.parent_ids(conn, child) == []
        assert kb.parent_ids(conn, other) == [tid]  # only the named edge changed
        assert kb.get_task(conn, child).status == "ready"
    line = json.loads((kb.kanban_home() / "audit" / "kanban-admin.jsonl").read_text().splitlines()[-1])
    assert line["action"] == "unlink" and line["parent_id"] == tid and line["task_id"] == child
    assert "error" in json.loads(kt._handle_unlink({"parent_id": tid, "child_id": child, "reason": "again"}))


@pytest.mark.parametrize("env_key,value", [
    ("HERMES_KANBAN_TASK", "t_foreign"),
    ("HERMES_DELEGATED_CHILD_CONTEXT", "1"),
    ("HERMES_PROFILE", "duda"),
])
def test_unlink_fenced_for_workers_delegates_and_other_profiles(board, monkeypatch, env_key, value):
    kb, kbc, kt, tid = board
    with kbc.connect() as conn:
        child = kb.create_task(conn, title="child", assignee="default", parents=[tid])
    monkeypatch.setenv(env_key, value)
    assert "error" in json.loads(kt._handle_unlink({"parent_id": tid, "child_id": child, "reason": "x"}))
    with kbc.connect() as conn:
        assert kb.parent_ids(conn, child) == [tid]
    assert not (kb.kanban_home() / "audit").exists()


def test_unlink_requires_reason_and_refuses_running_child(board):
    kb, kbc, kt, tid = board
    with kbc.connect() as conn:
        child = kb.create_task(conn, title="child", assignee="default", parents=[tid])
    assert "error" in json.loads(kt._handle_unlink({"parent_id": tid, "child_id": child, "reason": " "}))
    with kbc.connect() as conn:
        conn.execute("UPDATE tasks SET status='running' WHERE id=?", (child,))
        conn.commit()
    assert "error" in json.loads(kt._handle_unlink({"parent_id": tid, "child_id": child, "reason": "x"}))
    with kbc.connect() as conn:
        assert kb.parent_ids(conn, child) == [tid]


def test_unlink_via_registry(board):
    from model_tools import handle_function_call
    kb, kbc, _kt, tid = board
    with kbc.connect() as conn:
        child = kb.create_task(conn, title="child", assignee="default", parents=[tid])
    r = json.loads(handle_function_call("kanban_unlink", {"parent_id": tid, "child_id": child, "reason": "teste"}))
    assert r["ok"]
