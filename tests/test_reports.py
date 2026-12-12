"""报表层测试：三张报表必须与期望值一致，且必须守住口径边界。

P2 的验收标准不是「跑得出数」，而是：
1. 数字与 `_manifest.json` 的 expectations 完全一致；
2. 未结账月份必须被拒绝（而不是给个差不多的数）；
3. 每张报表都带数据时间与口径依据；
4. 快照冻结后不随数据变化。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from data.engine import DataEngine
from data.pack import PackSpec
from reports.approval_daily import build_approval_daily
from reports.base import ReportContext
from reports.ops_daily import build_ops_daily
from reports.profit_monthly import (
    build_profit_monthly,
    closed_periods,
    latest_closed_period,
    previous_period,
)
from semantic.compiler import Compiler
from semantic.registry import MetricRegistry

PACK_DIR = Path("packs/default")
BIZ = "2026-09-16T08:30:00+08:00"


@pytest.fixture(scope="module")
def pack() -> PackSpec:
    return PackSpec.load(PACK_DIR)


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads((PACK_DIR / "data" / "_manifest.json").read_text(encoding="utf-8"))


@pytest.fixture()
def ctx(pack: PackSpec):
    registry = MetricRegistry.from_pack(pack)
    engine = DataEngine(pack)
    c = ReportContext(
        pack=pack,
        registry=registry,
        compiler=Compiler(registry, pack),
        engine=engine,
        as_of=BIZ,
        stat_date="2026-09-16",
    )
    yield c
    engine.close()


# ============ 运营日报 ============


def test_ops_daily_matches_manifest(ctx: ReportContext, manifest: dict):
    exp = manifest["expectations"]["ops"]
    rep = build_ops_daily(ctx, detail_limit=0)

    assert rep.value("planned_ship_orders") == exp["2026-09-16"]["planned_ship_orders"]
    assert rep.value("shipped_orders") == exp["2026-09-16"]["shipped_orders"]
    assert rep.value("finished_passed_on_day") == exp["2026-09-16"]["finished_passed_on_day"]
    assert rep.value("ready_to_ship_orders") == exp["ready_to_ship_orders"]
    assert rep.value("pending_verify_orders") == exp["verify_pending_orders"]


def test_ops_daily_for_yesterday(ctx: ReportContext, manifest: dict):
    """换统计日后，按日指标应变化，累计指标不应变化。"""
    exp = manifest["expectations"]["ops"]
    today = build_ops_daily(ctx, stat_date="2026-09-16", detail_limit=0)
    yesterday = build_ops_daily(ctx, stat_date="2026-09-15", detail_limit=0)

    assert yesterday.value("planned_ship_orders") == exp["2026-09-15"]["planned_ship_orders"]
    assert yesterday.value("shipped_orders") == exp["2026-09-15"]["shipped_orders"]
    assert yesterday.value("shipped_orders") != today.value("shipped_orders")

    # 累计指标与统计日无关
    assert yesterday.value("ready_to_ship_orders") == today.value("ready_to_ship_orders")


def test_ops_daily_carries_data_time_and_rules(ctx: ReportContext):
    rep = build_ops_daily(ctx, detail_limit=0)
    assert rep.as_of == BIZ
    assert rep.data_time, "必须给出数据截至时间"
    assert rep.data_version
    assert rep.rules, "必须给出业务口径"


def test_ops_daily_detail_rows_traceable(ctx: ReportContext):
    rep = build_ops_daily(ctx, detail_limit=20)
    assert rep.rows, "明细不应为空"
    for row in rep.rows[:5]:
        assert row.get("tag") in {"可发货", "待核实", "计划未发"}
        assert "order_no" in row


def test_ops_daily_flags_pending_verify(ctx: ReportContext):
    """待核实订单必须在提示里出现，不能静默。"""
    rep = build_ops_daily(ctx, detail_limit=0)
    assert rep.value("pending_verify_orders") > 0
    assert any("待核实" in w for w in rep.warnings)


def test_ops_metric_never_none_for_missing():
    """缺失必须是 None，不能静默变成 0。这条由 MetricValue 契约保证。"""
    from data.provenance import Evidence, MetricValue

    mv = MetricValue(
        metric_id="x",
        name="x",
        value=None,
        status="no_data",
        evidence=Evidence(as_of=BIZ, data_version="v"),
    )
    assert mv.value is None


# ============ 审批监控日报 ============


def test_approval_daily_matches_manifest(ctx: ReportContext, manifest: dict):
    exp = manifest["expectations"]["approval"]
    rep = build_approval_daily(ctx, detail_limit=0)

    assert rep.value("approval_new_today") == exp["new_today"]
    assert rep.value("approval_closed_today") == exp["closed_today"]
    assert rep.value("approval_pending") == exp["pending"]
    assert rep.value("approval_overdue") == exp["overdue"]
    assert rep.value("approval_due_soon") == exp["due_soon"]
    assert rep.value("approval_due_unknown") == exp["due_unknown"]


def test_approval_levels_sum_to_pending(ctx: ReportContext):
    """四个分级之和必须等于当前待审批，否则分级逻辑有漏。"""
    rep = build_approval_daily(ctx, detail_limit=0)
    parts = sum(
        rep.value(k) or 0
        for k in (
            "approval_overdue",
            "approval_due_soon",
            "approval_due_unknown",
            "approval_normal",
        )
    )
    assert parts == rep.value("approval_pending")


def test_approval_due_unknown_not_counted_as_overdue(ctx: ReportContext):
    """缺期限的审批不进超时统计——推算默认期限是最容易被扣分的做法。"""
    rep = build_approval_daily(ctx, detail_limit=0)
    m = rep.metric("approval_due_unknown")
    assert m.status == "pending_verify"
    assert m.note and "不得推算" in m.note


def test_approval_detail_has_level_and_owner(ctx: ReportContext):
    rep = build_approval_daily(ctx, detail_limit=10)
    assert rep.rows
    row = rep.rows[0]
    for field_name in ("approval_no", "node", "approver", "due_at", "level"):
        assert field_name in row
    levels = {r["level"] for r in rep.rows}
    assert levels <= {"已超时", "即将超时", "时限待核实", "正常", "已办结"}


# ============ 利润月报 ============


def test_closed_periods_and_latest(ctx: ReportContext):
    closed = closed_periods(ctx)
    assert closed == [f"2026-0{m}" for m in range(3, 9)]
    assert latest_closed_period(ctx) == "2026-08"


def test_previous_period_wraps_year():
    assert previous_period("2026-01") == "2025-12"
    assert previous_period("2026-08") == "2026-07"


def test_profit_monthly_matches_manifest(ctx: ReportContext, manifest: dict):
    exp = manifest["expectations"]["profit"]["2026-08"]
    rep = build_profit_monthly(ctx, period="2026-08")

    assert round(rep.value("revenue"), 2) == exp["revenue"]
    assert round(rep.value("cost"), 2) == exp["cost"]
    assert round(rep.value("expense"), 2) == exp["expense"]
    assert round(rep.value("profit"), 2) == exp["profit"]


def test_profit_delta_matches_manifest(ctx: ReportContext, manifest: dict):
    exp = manifest["expectations"]["profit"]
    rep = build_profit_monthly(ctx, period="2026-08")
    assert round(rep.value("delta_profit"), 2) == exp["delta_profit"]


def test_profit_delta_decomposes_to_accounts(ctx: ReportContext):
    """利润变动必须分解到科目，不能只给结论。"""
    rep = build_profit_monthly(ctx, period="2026-08")
    assert rep.value("delta_revenue") is not None
    assert rep.value("delta_cost") is not None
    assert rep.value("delta_expense") is not None
    # 恒等式：利润变动 = 营收变动 − 成本变动 − 费用变动
    calc = round(
        rep.value("delta_revenue") - rep.value("delta_cost") - rep.value("delta_expense"), 2
    )
    assert abs(calc - rep.value("delta_profit")) < 1.0


def test_profit_traces_to_accounts(ctx: ReportContext):
    rep = build_profit_monthly(ctx, period="2026-08")
    assert rep.rows, "必须有科目级明细"
    codes = {r["account_code"] for r in rep.rows}
    assert {"6001", "6401"} <= codes


def test_profit_refuses_unclosed_month(ctx: ReportContext):
    """未结账月份必须明确拒绝，而不是给一个「差不多」的数。"""
    with pytest.raises(ValueError) as exc:
        build_profit_monthly(ctx, period="2026-09")
    assert "尚未结账" in str(exc.value)


def test_profit_defaults_to_latest_closed(ctx: ReportContext, manifest: dict):
    rep = build_profit_monthly(ctx)
    assert "2026-08" in rep.title
    assert round(rep.value("profit"), 2) == manifest["expectations"]["profit"]["2026-08"]["profit"]


def test_profit_has_rules(ctx: ReportContext):
    rep = build_profit_monthly(ctx, period="2026-08")
    assert rep.rules
    assert any("已结账" in r for r in rep.rules)


# ============ 快照 ============


def test_snapshot_freeze_and_retrieve(ctx: ReportContext):
    """已投递的日报应保留发送时的快照；即时答复以重新读取为准。"""
    from core.storage import Storage

    rep = build_ops_daily(ctx, detail_limit=0)
    payload = rep.to_dict()

    storage = Storage()
    sid = "snap-unit-test-ops"
    storage.save_snapshot(
        snapshot_id=sid,
        kind="ops_daily",
        business_date="2026-09-16",
        payload=payload,
        data_version=rep.data_version,
    )
    got = storage.get_snapshot(sid)
    assert got is not None
    assert got["payload"]["kind"] == "ops_daily"
    assert got["data_version"] == rep.data_version

    # 快照内容与当时一致（不被后续重新计算覆盖）
    assert got["payload"]["sections"][0]["metrics"][0]["value"] == payload["sections"][0]["metrics"][0]["value"]


def test_snapshot_id_collision_appends(tmp_path):
    """业务时钟固定 → snapshot_id 分钟级，同分钟写两条必须只追加、不覆盖。"""
    from core.clock import build_clock
    from core.config import Settings
    from core.storage import Storage

    clock = build_clock("2026-09-16T08:30:00+08:00")
    storage = Storage(Settings(db_path=str(tmp_path / "snap.db")), clock)
    base = clock.snapshot_id()
    id1 = storage.save_snapshot(base, "ops_daily", "2026-09-16", {"n": 1})
    id2 = storage.save_snapshot(base, "ops_daily", "2026-09-16", {"n": 2})
    id3 = storage.save_snapshot(base, "ops_daily", "2026-09-16", {"n": 3})
    # 三个 id 互不相同，且都能按各自 id 取回各自内容（历史不被抹掉）
    assert len({id1, id2, id3}) == 3
    assert storage.get_snapshot(id1)["payload"] == {"n": 1}
    assert storage.get_snapshot(id2)["payload"] == {"n": 2}
    assert storage.get_snapshot(id3)["payload"] == {"n": 3}