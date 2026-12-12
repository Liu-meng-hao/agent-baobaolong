"""D1 对话会话层回归:树只追加、周报数字、越权拒绝、trace schema。"""

from __future__ import annotations

import pytest

from core.config import get_settings
from data.pack import PackSpec
from services import chat_session as cs
from services.session import open_session


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(cs, "_path", lambda: tmp_path / "chat.json")
    return tmp_path


def _sess(role):
    pack = PackSpec.load(get_settings().root / "packs" / "wx")
    return open_session(role_id=role, pack=pack)


def test_session_and_tree_append_only(store):
    s = _sess("supervisor")
    items = cs.list_sessions("supervisor", s)
    sid = items[0]["session_id"]
    r1 = cs.send(sid, None, "统一周报 2026-12-02 两线合计", s)
    r2 = cs.send(sid, r1["node"]["node_id"], "11 月月报", s)
    tree = cs.get_tree(sid)
    ids = [n["node_id"] for n in tree["nodes"]]
    assert ids[-2:] == [r1["node"]["node_id"], r2["node"]["node_id"]]
    assert tree["nodes"][-1]["parent_id"] == r1["node"]["node_id"]
    s.close()


def test_weekly_numbers_match_baseline(store):
    s = _sess("supervisor")
    sid = cs.list_sessions("supervisor", s)[0]["session_id"]
    r = cs.send(sid, None, "周报 2026-12-02", s)
    step = next(x for x in r["trace"]["steps"] if x["tool"] == "build_period_report")
    assert step["result"]["planned"] == 4865
    assert step["result"]["completion_rate"] == 97.00
    assert r["node"]["kind"] == "report"
    assert r["node"]["badge"] == "部分数据"
    s.close()


def test_manager_daily_denied_and_traced(store):
    s = _sess("manager")
    sid = cs.list_sessions("manager", s)[0]["session_id"]
    r = cs.send(sid, None, "看 A 线日报", s)
    assert r["node"]["kind"] == "deny"
    assert any(x["deny"] for x in r["trace"]["steps"])
    assert r["trace"]["trace_id"] == r["node"]["trace_id"]
    assert cs.get_trace(r["trace"]["trace_id"])["steps"]
    s.close()


def test_filler_cross_line_denied(store):
    s = _sess("line_a")
    sid = cs.list_sessions("line_a", s)[0]["session_id"]
    r = cs.send(sid, None, "B 线日报", s)
    assert r["node"]["kind"] == "deny"
    s.close()