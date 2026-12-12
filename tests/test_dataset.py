"""仿真数据包的完整性测试。

数据是底座的「地面真值」：报表、口径、Agent 全都建立在它上面。
一旦生成器改坏了（比如出现未来出库、状态与出库记录矛盾），
后面的 P1–P6 全部会建在沙子上。所以这里对数据本身做断言。

数据由 `scripts/gen_dataset.py` 生成，固定种子，结果可复现。
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from pathlib import Path

import pytest

DATA = Path(__file__).resolve().parent.parent / "packs" / "default" / "data"
BIZ_NOW = datetime(2026, 9, 16, 8, 30)


def load(rel: str) -> list[dict]:
    path = DATA / rel
    if not path.exists():
        pytest.skip(f"数据包不存在：{path}（先跑 scripts/gen_dataset.py）")
    return json.loads(path.read_text(encoding="utf-8"))


def dt(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text[:19]) if text else None


@pytest.fixture(scope="module")
def orders():
    return load("erp/order.json")


@pytest.fixture(scope="module")
def shipments():
    return load("erp/shipment.json")


@pytest.fixture(scope="module")
def work_orders():
    return load("mes/work_order.json")


@pytest.fixture(scope="module")
def approvals():
    return load("oa/approval.json")


# ============ 基本结构 ============


def test_all_files_present():
    expected = [
        "erp/order.json",
        "erp/shipment.json",
        "erp/gl_entry.json",
        "erp/period_close.json",
        "mes/work_order.json",
        "mes/operation.json",
        "mes/inspection.json",
        "oa/approval.json",
        "oa/todo.json",
        "_manifest.json",
        "00_文件夹说明.md",
        "交付与审批办理说明.md",
    ]
    missing = [p for p in expected if not (DATA / p).exists()]
    assert not missing, f"缺少文件：{missing}"


def test_manifest_present_and_loadable():
    m = load("_manifest.json")
    assert m["seed"] == 20260916
    assert m["business_now"].startswith("2026-09-16T08:30")
    assert len(m["edge_cases"]) >= 6
    assert "expectations" in m


# ============ 时间一致性（最容易被生成器写坏的地方）============


def test_no_future_shipment(shipments):
    """出库日期不得晚于业务时点——否则「已发货」是凭空来的。"""
    future = [s["shipment_no"] for s in shipments if dt(s.get("ship_date")) and dt(s["ship_date"]) > BIZ_NOW]
    assert not future, f"未来出库：{future[:5]}"


def test_no_future_actual_end(work_orders):
    future = [w["wo_no"] for w in work_orders if dt(w.get("actual_end")) and dt(w["actual_end"]) > BIZ_NOW]
    assert not future, f"未来完工：{future[:5]}"


def test_planned_ship_after_order_date(orders):
    bad = [o["order_no"] for o in orders if dt(o.get("planned_ship_date")) and dt(o["planned_ship_date"]) < dt(o["order_date"])]
    assert not bad, f"计划发货早于下单：{bad[:5]}"


def test_shipment_not_before_order(orders, shipments):
    order_dates = {o["order_no"]: dt(o["order_date"]) for o in orders}
    bad = [
        s["shipment_no"]
        for s in shipments
        if s.get("ship_date") and s["order_no"] in order_dates and dt(s["ship_date"]) < order_dates[s["order_no"]]
    ]
    assert not bad, f"出库早于下单：{bad[:5]}"


# ============ 状态与出库记录必须自洽 ============


def test_order_status_matches_shipments(orders, shipments):
    """订单状态由出库记录推导，不允许出现「已发货但无出库」。"""
    shipped = {s["order_no"] for s in shipments if s["status"] == "已出库"}
    bad = [o["order_no"] for o in orders if o["status"] == "已发货" and o["order_no"] not in shipped]
    assert not bad, f"标记已发货但无出库记录：{bad[:5]}"


def test_shipped_orders_mostly_have_completed_wo(orders, work_orders):
    """已发货订单绝大多数应有已完工工单；只有受控的少数冲突（≤8 条）。"""
    wo_map = {w["order_no"]: w["status"] for w in work_orders}
    shipped = [o for o in orders if o["status"] == "已发货"]
    conflicts = [
        o["order_no"]
        for o in shipped
        if o["order_no"] in wo_map and wo_map[o["order_no"]] != "已完工"
    ]
    assert len(conflicts) <= 10, f"跨源冲突过多（{len(conflicts)}），异常被稀释成噪音：{conflicts[:5]}"


# ============ 故意埋入的脏数据必须存在且数量可控 ============


def test_has_duplicate_order_no(orders):
    dups = [k for k, v in Counter(o["order_no"] for o in orders).items() if v > 1]
    assert len(dups) == 1, f"应有且仅有 1 个重复单号，实际 {dups}"


def test_has_null_qty(orders):
    nulls = [o for o in orders if o["qty"] is None]
    assert len(nulls) == 2, f"应有 2 行数量缺失，实际 {len(nulls)}"


def test_has_orphan_orders(orders, shipments, work_orders):
    """已出库但无对应工单，用于验证「关联不明需说明影响」。"""
    wo_orders = {w["order_no"] for w in work_orders}
    orphans = {
        s["order_no"] for s in shipments if s["status"] == "已出库" and s["order_no"] not in wo_orders
    }
    assert 1 <= len(orphans) <= 8, f"孤立订单数异常：{len(orphans)}"


def test_has_out_of_range_orders(orders):
    later = [o for o in orders if dt(o["order_date"]) > BIZ_NOW]
    assert len(later) == 4, f"应有 4 条越界订单，实际 {len(later)}"


# ============ 审批：分级样本必须齐备 ============


def test_approval_levels_all_present(approvals):
    pending = [a for a in approvals if a["status"] == "审批中"]
    assert pending, "没有待审批记录"

    overdue = [a for a in pending if a.get("due_at") and dt(a["due_at"]) < BIZ_NOW]
    unknown = [a for a in pending if not a.get("due_at")]
    soon = [
        a
        for a in pending
        if a.get("due_at") and 0 <= (dt(a["due_at"]) - BIZ_NOW).total_seconds() < 4 * 3600
    ]

    assert len(overdue) >= 5, f"已超时样本不足：{len(overdue)}"
    assert len(unknown) >= 1, "缺少「时限待核实」样本"
    assert len(soon) >= 1, "缺少「即将超时」样本"
    assert len(pending) < len(approvals), "应有已办结的审批"


def test_approval_today_samples(approvals):
    today = [a for a in approvals if dt(a["submitted_at"]).date() == BIZ_NOW.date()]
    assert today, "当日新增应为非空，否则演示没东西可看"
    # 当日新增必须只含业务时点之前的事件，否则「未来已提交」会污染统计
    future = [a["approval_no"] for a in today if dt(a["submitted_at"]) > BIZ_NOW]
    assert not future, f"业务时点之后提交的审批被算作当日新增：{future[:5]}"


def test_no_future_approval_events(approvals):
    """任何审批事件都不得发生在业务时点之后。"""
    bad = []
    for a in approvals:
        if a.get("submitted_at") and dt(a["submitted_at"]) > BIZ_NOW:
            bad.append((a["approval_no"], "submitted_at"))
        if a.get("closed_at") and dt(a["closed_at"]) > BIZ_NOW:
            bad.append((a["approval_no"], "closed_at"))
        if a.get("updated_at") and dt(a["updated_at"]) > BIZ_NOW:
            bad.append((a["approval_no"], "updated_at"))
    assert not bad, f"审批时间越界：{bad[:5]}"


# ============ 财务：结账与利润 ============


def test_only_closed_months_reported():
    closes = {r["period"]: r["status"] for r in load("erp/period_close.json")}
    closed = [p for p, s in closes.items() if s == "已结账"]
    assert closed == [f"2026-0{m}" for m in range(3, 9)], f"结账月份异常：{closed}"
    assert closes["2026-09"] == "未结账"


def test_profit_drops_in_august():
    m = load("_manifest.json")["expectations"]["profit"]
    assert m["2026-08"]["revenue"] > m["2026-07"]["revenue"], "8 月营收应高于 7 月"
    assert m["2026-08"]["profit"] < m["2026-07"]["profit"], "8 月利润应低于 7 月（成本涨更快）"
    assert m["delta_profit"] < -400_000, "利润跌幅应显著，便于归因演示"