"""P5 写入闭环测试：起草 → 授权确认 → 幂等写入 → 回执 → 回查。

四条必须守住的题面要求：
1. 得���授权确认才写入（没有确认，任何路径都写不进去）；
2. 返回待办编号且可回查；
3. 重复确认不重复创建；
4. 关键动作留痕（起草/确认/写入/拒绝）。
"""

from __future__ import annotations

import pytest

from core.clock import build_clock
from core.config import Settings
from core.storage import Storage
from semantic.policy import PermissionDenied, build_role
from services.oa import OAWriter, compute_idem_key

BIZ = "2026-09-16T08:30:00+08:00"


@pytest.fixture()
def storage(tmp_path):
    settings = Settings(db_path=str(tmp_path / "test.db"))
    clock = build_clock(BIZ)
    return Storage(settings, clock), clock


@pytest.fixture()
def writer(storage):
    st, clock = storage
    pack = __import__("data.pack", fromlist=["PackSpec"]).PackSpec.load("packs/default")
    policy = build_role(pack, "manager")
    return OAWriter(st, clock, policy)


@pytest.fixture()
def employee_writer(storage):
    st, clock = storage
    from data.pack import PackSpec

    pack = PackSpec.load("packs/default")
    policy = build_role(pack, "employee", actor="刘洋")
    return OAWriter(st, clock, policy)


def _draft(writer, **kwargs):
    default = {
        "title": "核实发货差异",
        "owner": "张建国",
        "due_at": "2026-09-18T18:00:00+08:00",
        "requirement": "核对 ERP 出库与 MES 工单状态",
        "related_no": "SO-202609-0201",
    }
    default.update(kwargs)
    return writer.draft(**default)


# ============ 起草不写入 ============


def test_draft_does_not_write(writer, storage):
    st, _ = storage
    draft = _draft(writer)
    assert draft.status == "pending"
    assert st.count_written_todos() == 0, "起草阶段不得写入待办"


def test_draft_persisted_for_later_confirm(writer, storage):
    """草稿必须落库——确认是一个独立动作，可能隔很久。"""
    st, _ = storage
    draft = _draft(writer)
    got = st.get_draft(draft.draft_id)
    assert got is not None
    assert got["status"] == "pending"
    assert got["payload"]["owner"] == "张建国"


def test_draft_shows_four_fields(writer):
    """题面要求展示：关联对象、负责人、期限、处理要求。"""
    draft = _draft(writer)
    assert draft.related_no and draft.owner and draft.due_at and draft.requirement


def test_draft_flags_missing_owner(writer):
    draft = _draft(writer, owner="")
    assert any("负责人" in n for n in draft.notes)


# ============ 确认才写入 ============


def test_commit_creates_todo(writer, storage):
    st, _ = storage
    draft = _draft(writer)
    receipt = writer.commit(draft.draft_id)
    assert receipt.created is True
    assert receipt.todo_no.startswith("OA-TD-2026-")
    assert st.count_written_todos() == 1

    rec = writer.get(receipt.todo_no)
    assert rec is not None
    assert rec["owner"] == "张建国"
    assert rec["status"] == "进行中"
    assert rec["idem_key"] == draft.idem_key


def test_commit_marks_draft_committed(writer, storage):
    st, _ = storage
    draft = _draft(writer)
    writer.commit(draft.draft_id)
    assert st.get_draft(draft.draft_id)["status"] == "committed"


def test_commit_unknown_draft_raises(writer):
    with pytest.raises(ValueError):
        writer.commit("no_such_draft")


# ============ 幂等：重复确认不重复创建 ============


def test_commit_twice_returns_same_number(writer, storage):
    st, _ = storage
    draft = _draft(writer)
    first = writer.commit(draft.draft_id)
    second = writer.commit(draft.draft_id)

    assert first.todo_no == second.todo_no
    assert first.created is True
    assert second.created is False
    assert st.count_written_todos() == 1, "重复确认不得产生第二条待办"


def test_same_content_new_draft_hits_idempotency(writer, storage):
    """内容相同、草稿号不同的两次起草，确认后应落到同一条待办。"""
    st, _ = storage
    d1 = _draft(writer)
    r1 = writer.commit(d1.draft_id)

    d2 = _draft(writer, title="核实发货差异")  # 同内容
    r2 = writer.commit(d2.draft_id)

    assert r1.todo_no == r2.todo_no
    assert r2.created is False
    assert st.count_written_todos() == 1


def test_different_content_creates_new_todo(writer, storage):
    st, _ = storage
    r1 = writer.commit(_draft(writer, title="核实发货差异").draft_id)
    r2 = writer.commit(_draft(writer, title="另一个不同的跟进事项").draft_id)

    assert r1.todo_no != r2.todo_no
    assert st.count_written_todos() == 2


def test_idem_key_is_content_based():
    """幂等键只看业务内容，不含时间戳——否则每次都是新键，幂等失效。"""
    a = compute_idem_key(
        actor="manager", title="t", owner="张",
        due_at="2026-09-18", related_no="SO-1", requirement="r",
    )
    b = compute_idem_key(
        actor="manager", title="t", owner="张",
        due_at="2026-09-18", related_no="SO-1", requirement="r",
    )
    c = compute_idem_key(
        actor="manager", title="t2", owner="张",
        due_at="2026-09-18", related_no="SO-1", requirement="r",
    )
    assert a == b
    assert a != c


# ============ 拒绝与权限 ============


def test_reject_prevents_commit(writer, storage):
    st, _ = storage
    draft = _draft(writer)
    assert writer.reject(draft.draft_id, reason="不需要跟进") is True
    assert st.get_draft(draft.draft_id)["status"] == "rejected"

    with pytest.raises(ValueError):
        writer.commit(draft.draft_id)
    assert st.count_written_todos() == 0


def test_employee_cannot_draft(employee_writer):
    with pytest.raises(PermissionDenied):
        _draft(employee_writer)


def test_employee_cannot_commit(writer, employee_writer):
    draft = _draft(writer)
    with pytest.raises(PermissionDenied):
        employee_writer.commit(draft.draft_id)


# ============ 留痕 ============


def test_audit_records_all_steps(writer, storage):
    st, _ = storage
    draft = _draft(writer)
    writer.commit(draft.draft_id)

    with st.connect() as conn:
        rows = conn.execute(
            "SELECT event, decision FROM audit_log WHERE event LIKE 'todo.%' ORDER BY id"
        ).fetchall()
    events = [r["event"] for r in rows]

    assert "todo.draft" in events
    assert "todo.write" in events


def test_audit_records_idem_hit(writer, storage):
    st, _ = storage
    d1 = _draft(writer)
    writer.commit(d1.draft_id)

    d2 = _draft(writer)
    writer.commit(d2.draft_id)

    with st.connect() as conn:
        rows = conn.execute(
            "SELECT event FROM audit_log WHERE event = 'todo.idem_hit'"
        ).fetchall()
    assert rows, "幂等命中必须留痕"


def test_audit_records_reject(writer, storage):
    st, _ = storage
    draft = _draft(writer)
    writer.reject(draft.draft_id, reason="测试拒绝")

    with st.connect() as conn:
        rows = conn.execute(
            "SELECT decision FROM audit_log WHERE event = 'todo.reject'"
        ).fetchall()
    assert rows and rows[0]["decision"] == "rejected"


# ============ 智能体只许起草，不许提交 ============


def test_agent_tools_cannot_commit(storage):
    """提交工具绝不能出现在 agent 工具集里——否则模型可能自己"确认"。"""
    from data.pack import PackSpec
    from tools.oa import AGENT_TOOL_NAMES, HUMAN_ONLY_TOOL_NAMES, build_oa_tools

    st, clock = storage
    pack = PackSpec.load("packs/default")
    policy = build_role(pack, "manager")
    writer = OAWriter(st, clock, policy)

    names = {t.name for t in build_oa_tools(writer, policy)}
    assert names & AGENT_TOOL_NAMES
    assert not (names & HUMAN_ONLY_TOOL_NAMES), "提交工具泄漏到 agent 工具集"

    assert "oa_draft_todo" in names
    assert "oa_commit_todo" not in names


def test_draft_tool_returns_confirmation_card(storage):
    """起草工具返回的必须是「待确认」而非「已创建」。"""
    from data.pack import PackSpec
    from tools.oa import build_oa_tools

    st, clock = storage
    pack = PackSpec.load("packs/default")
    policy = build_role(pack, "manager")
    tools = {t.name: t for t in build_oa_tools(OAWriter(st, clock, policy), policy)}

    out = tools["oa_draft_todo"].invoke(
        {
            "title": "核实发货差异",
            "owner": "张建国",
            "due_at": "2026-09-18T18:00:00+08:00",
            "requirement": "核对状态",
            "related_no": "SO-202609-0201",
        }
    )
    assert out["status"] == "pending_confirmation"
    assert "待办确认" in out["card"]
    assert st.count_written_todos() == 0