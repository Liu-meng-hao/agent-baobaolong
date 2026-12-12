"""记忆与口径变更提案测试。

这一层要守四条硬性质：
1. **铁律**：记忆不存数值（用类型与工具集双重保证）；
2. **权威性**：低权威不得覆盖高权威；
3. **草稿闸门**：Agent 提议必须人工采纳才生效；
4. **口径唯一**：口径只住语义层，覆盖必须显式、带版本、可追溯。
"""

from __future__ import annotations

import pytest

from core.clock import build_clock
from core.config import Settings
from core.storage import Storage
from memory.policy import MemoryPolicy
from memory.proposal import ProposalQueue
from memory.store import Authority, MemoryEntry, MemoryStatus, MemoryStore

BIZ = "2026-09-16T08:30:00+08:00"


@pytest.fixture()
def env(tmp_path):
    settings = Settings(db_path=str(tmp_path / "mem.db"))
    clock = build_clock(BIZ)
    storage = Storage(settings, clock)
    store = MemoryStore(storage, clock, settings)
    return storage, clock, store


@pytest.fixture()
def policy(env):
    _storage, clock, store = env
    return MemoryPolicy(store, clock)


@pytest.fixture()
def proposals(env):
    storage, clock, _store = env
    return ProposalQueue(storage, clock)


# ============ 存储与权威性 ============


def test_put_and_get(policy):
    policy.remember_preference("u1", "granularity", "quarter")
    entry = policy.store.get("user", "u1", "pref.granularity")
    assert entry is not None
    assert entry.value == "quarter"
    assert entry.authority == int(Authority.USER_EXPLICIT)


def test_lower_authority_cannot_overwrite(policy):
    """用户显式偏好（3）不能被 Agent 推断（2）覆盖。"""
    policy.remember_preference("u1", "granularity", "quarter")

    entry = MemoryEntry(
        id=None,
        ns="user",
        ns_key="u1",
        key="pref.granularity",
        value="month",
        authority=int(Authority.USER_INFERRED),
    )
    result = policy.store.put(entry)
    assert result == -1, "低权威覆盖应被拒绝"

    current = policy.store.get("user", "u1", "pref.granularity")
    assert current.value == "quarter"


def test_higher_authority_overwrites_and_marks_expired(policy):
    """高权威覆盖后，旧条目变 expired 而非删除——保留历史可解释。"""
    policy.remember_preference("u1", "granularity", "month")
    policy.remember_preference("u1", "granularity", "quarter")

    current = policy.store.get("user", "u1", "pref.granularity")
    assert current.value == "quarter"

    all_entries = policy.store.list("user", "u1", include_expired=True)
    assert len(all_entries) == 2
    statuses = {e.status for e in all_entries}
    assert MemoryStatus.EXPIRED.value in statuses


# ============ 注入 ============


def test_injection_renders_preference(policy):
    policy.remember_preference("u1", "granularity", "quarter")
    inj = policy.build_injection("u1")
    assert "granularity = quarter" in inj.text
    assert inj.chars <= 3000


def test_injection_renders_string_value_without_crashing(policy):
    """偏好值是纯字符串时不得崩溃——曾经的 AttributeError。"""
    policy.remember_preference("u1", "view", "ops")
    inj = policy.build_injection("u1")
    assert "ops" in inj.text


def test_injection_respects_scope_filter(policy):
    """带 requires_scope 的记忆，对无该 scope 的角色不可见。"""
    policy.store.put(
        MemoryEntry(
            id=None,
            ns="user",
            ns_key="u1",
            key="pref.profit_view",
            value={"value": "monthly", "requires_scope": "profit.read"},
            authority=int(Authority.USER_EXPLICIT),
        )
    )
    policy.remember_preference("u1", "granularity", "quarter")

    with_scope = policy.build_injection("u1", allowed_scopes={"profit.read"})
    assert "profit_view" in with_scope.text

    without = policy.build_injection("u1", allowed_scopes={"ops.read"})
    assert "profit_view" not in without.text
    assert "granularity" in without.text


def test_injection_budget_drops_low_priority(policy):
    for i in range(30):
        policy.remember_preference("u1", f"k{i}", f"v{i}")
    inj = policy.build_injection("u1", budget_chars=300)
    assert inj.chars <= 340
    assert inj.dropped, "超预算时必须记录被丢弃的条目"


def test_pointer_memory_is_not_a_number(policy):
    """铁律：指针只存快照号，不存数值。"""
    entry = policy.remember_pointer("u1", "last_ops", "snap-20260916-0830")
    assert entry.value["snapshot_id"] == "snap-20260916-0830"
    assert "value" not in entry.value


# ============ 草稿闸门 ============


def test_propose_note_is_draft_not_active(policy):
    entry = policy.propose_note("cost_spike", "疑似原材料涨价")
    assert entry.status == MemoryStatus.DRAFT.value

    inj = policy.build_injection("u1")
    assert "原材料涨价" not in inj.text, "草稿不得进上下文"


def test_approve_note_makes_it_visible(policy):
    entry = policy.propose_note("cost_spike", "疑似原材料涨价")
    assert policy.approve_note(entry.id, approved_by="manager")

    inj = policy.build_injection("u1")
    assert "原材料涨价" in inj.text


def test_reject_note_stays_hidden(policy):
    entry = policy.propose_note("bad_idea", "错误推测")
    assert policy.reject_note(entry.id, rejected_by="manager", reason="无依据")

    inj = policy.build_injection("u1")
    assert "错误推测" not in inj.text


def test_approve_twice_is_noop(policy):
    entry = policy.propose_note("x", "y")
    assert policy.approve_note(entry.id, approved_by="m") is True
    assert policy.approve_note(entry.id, approved_by="m") is False


# ============ 冲突裁决 ============


def test_conflict_prefers_higher_authority(policy):
    high = MemoryEntry(id=1, ns="user", ns_key="u1", key="pref.x", value="a",
                       authority=int(Authority.USER_EXPLICIT))
    low = MemoryEntry(id=2, ns="user", ns_key="u1", key="pref.x", value="b",
                      authority=int(Authority.AGENTS_NOTE))
    winner, notes = policy.resolve_conflict([low, high])
    assert winner.value == "a"
    assert notes, "覆盖低权威时必须给出说明"


# ============ 口径变更提案 ============


def test_proposal_does_not_apply_until_approved(proposals):
    p = proposals.propose(
        metric_id="planned_ship_orders",
        field="rule_doc",
        new_value="新口径",
        old_value="旧口径",
        proposed_by="manager",
    )
    assert p.status == "pending"
    assert proposals.active_overrides() == {}, "提案阶段不得产生覆盖"


def test_approve_creates_override_with_version(proposals):
    p = proposals.propose(
        metric_id="planned_ship_orders", field="rule_doc", new_value="v1 口径"
    )
    res = proposals.approve(p.id, approved_by="manager")
    assert res["version"] == 1

    overrides = proposals.active_overrides()
    assert overrides["planned_ship_orders"]["rule_doc"] == "v1 口径"


def test_reapprove_increments_version(proposals):
    p1 = proposals.propose(metric_id="m1", field="rule_doc", new_value="v1")
    proposals.approve(p1.id, approved_by="m")

    p2 = proposals.propose(metric_id="m1", field="rule_doc", new_value="v2")
    res = proposals.approve(p2.id, approved_by="m")
    assert res["version"] == 2


def test_cannot_approve_twice(proposals):
    p = proposals.propose(metric_id="m1", field="rule_doc", new_value="v1")
    proposals.approve(p.id, approved_by="m")
    with pytest.raises(ValueError):
        proposals.approve(p.id, approved_by="m")


def test_reject_proposal_creates_no_override(proposals):
    p = proposals.propose(metric_id="m1", field="rule_doc", new_value="v1")
    assert proposals.reject(p.id, rejected_by="m", reason="不需要")
    assert proposals.active_overrides() == {}


def test_proposal_card_shows_impact(proposals):
    p = proposals.propose(
        metric_id="planned_ship_orders",
        field="rule_doc",
        new_value="新口径",
        impact=[{"report": "企业运营日报", "group": "ops"}],
    )
    card = p.card()
    assert "企业运营日报" in card
    assert "确认" in card


# ============ 语义层覆盖生效 ============


def test_registry_applies_override(tmp_path):
    from data.pack import PackSpec
    from semantic.registry import MetricRegistry

    pack = PackSpec.load("packs/default")
    base = MetricRegistry.from_pack(pack)
    original = base.get("planned_ship_orders").rule_doc

    overridden = MetricRegistry.from_pack(
        pack, overrides={"planned_ship_orders": {"rule_doc": "覆盖后的口径"}}
    )
    assert overridden.get("planned_ship_orders").rule_doc == "覆盖后的口径"
    assert overridden.get("planned_ship_orders").rule_doc != original
    assert "planned_ship_orders" in overridden.overridden


def test_registry_rejects_dangerous_field():
    """不允许通过覆盖改 formula——那会把报表改错。"""
    from data.pack import PackSpec
    from semantic.registry import MetricRegistry

    pack = PackSpec.load("packs/default")
    reg = MetricRegistry.from_pack(
        pack, overrides={"planned_ship_orders": {"formula": "SELECT 1"}}
    )
    assert reg.get("planned_ship_orders").formula != "SELECT 1"


# ============ 工具集边界 ============


def test_memory_tools_never_write_numbers(tmp_path):
    """工具集里不存在「写入数值」的工具——铁律在工具层兜底。"""
    from data.pack import PackSpec
    from memory.policy import MemoryPolicy as MP
    from memory.proposal import ProposalQueue as PQ
    from semantic.policy import build_role
    from tools.memory_tools import build_memory_tools

    settings = Settings(db_path=str(tmp_path / "t.db"))
    clock = build_clock(BIZ)
    storage = Storage(settings, clock)
    store = MemoryStore(storage, clock, settings)
    mem = MP(store, clock)
    props = PQ(storage, clock)
    pack = PackSpec.load("packs/default")
    role = build_role(pack, "manager")

    names = {t.name for t in build_memory_tools(mem, props, None, "u1", role)}
    assert "remember_preference" in names
    assert "propose_metric_change" in names
    for forbidden in ("remember_value", "cache_number", "set_metric_value"):
        assert forbidden not in names


def test_propose_metric_change_requires_write_scope(tmp_path):
    from data.pack import PackSpec
    from memory.policy import MemoryPolicy as MP
    from memory.proposal import ProposalQueue as PQ
    from semantic.policy import build_role
    from semantic.registry import MetricRegistry
    from tools.memory_tools import build_memory_tools

    settings = Settings(db_path=str(tmp_path / "t2.db"))
    clock = build_clock(BIZ)
    storage = Storage(settings, clock)
    store = MemoryStore(storage, clock, settings)
    mem = MP(store, clock)
    props = PQ(storage, clock)
    pack = PackSpec.load("packs/default")
    registry = MetricRegistry.from_pack(pack)

    employee = build_role(pack, "employee", actor="刘洋")
    names = {t.name for t in build_memory_tools(mem, props, registry, "u1", employee)}
    assert "propose_metric_change" not in names, "员工不应能改全系统口径"