#!/usr/bin/env python3
"""生成竞赛仿真数据包（ERP / MES / OA）。

设计原则
--------
1. **确定性**：固定随机种子，每次生成结果一致，便于回归。
2. **状态互相推导，不各自随机**：
   订单状态 ← 出库记录；工单状态 ← 订单是否已发货；审批状态 ← 提交时间。
   否则会造出「已出库但没生产」「未来已发货」这类不可能的数据，
   把「异常」稀释成噪音，演示时看不出哪条是真的脏数据。
3. **故意埋脏，且数量可控**：异常是少数且被登记，让适配器有可断言的靶子。
4. **自带期望值**：生成后算出报表应有的数字写进 manifest，
   让 P2 的报表可以直接做回归断言。
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import datetime, timedelta
from pathlib import Path

SEED = 20260916
BIZ_NOW = datetime(2026, 9, 16, 8, 30)
TZ = "+08:00"

CUSTOMERS = [
    ("C001", "华北矿业集团"),
    ("C002", "晋阳选煤有限公司"),
    ("C003", "中条山有色金属"),
    ("C004", "平顶山能源股份"),
    ("C005", "徐州重机装备"),
    ("C006", "焦作煤业集团"),
    ("C007", "长治钢铁有限公司"),
    ("C008", "鹤壁煤化工"),
]

PRODUCTS = [
    ("ZS-1230", "直线振动筛 1230", 186000.0, 132000.0),
    ("ZS-1545", "直线振动筛 1545", 246000.0, 178000.0),
    ("ZS-1848", "圆振动筛 1848", 312000.0, 228000.0),
    ("SB-800", "聚氨酯筛板 800", 4600.0, 3100.0),
    ("JZ-45", "箱式激振器 45", 28000.0, 19800.0),
    ("GL-12", "给料机 12", 96000.0, 68000.0),
]

APPROVAL_TYPES = [("采购申请", 2), ("采购付款", 2), ("差旅报销", 1), ("合同用印", 3), ("设备维修", 1)]
NODES = ["部门审批", "财务审批", "总经理审批"]
APPROVERS = ["张建国", "李慧敏", "王振华", "赵晓东", "陈立群"]
SUBMITTERS = ["刘洋", "孙倩", "周涛", "吴敏", "郑凯", "冯磊"]
OPS = ["下料", "焊接", "机加工", "装配", "喷涂"]

EDGE_CASES: list[dict] = []


def fmt_dt(dt: datetime | None) -> str | None:
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + TZ if dt else None


def parse_dt(text: str) -> datetime:
    return datetime.fromisoformat(text[:19])


def add_workdays(start: datetime, days: int) -> datetime:
    d, added = start, 0
    while added < days:
        d += timedelta(days=1)
        if d.weekday() < 5:
            added += 1
    return d


def at(dt: datetime, hour: int, minute: int = 0) -> datetime:
    return dt.replace(hour=hour, minute=minute, second=0, microsecond=0)


def record_edge(kind: str, label: str, refs: list[str], note: str) -> None:
    EDGE_CASES.append({"kind": kind, "label": label, "refs": refs, "note": note})


# ============================================================
# ERP 订单与出库
# ============================================================


def build_orders() -> list[dict]:
    orders: list[dict] = []
    seq = 0
    for month in range(3, 10):
        month_start = datetime(2026, month, 1)
        for _ in range(34):
            day = month_start + timedelta(days=random.randint(0, 26))
            if day > at(BIZ_NOW, 0):
                day = at(BIZ_NOW, 0) - timedelta(days=1)
            seq += 1
            code, pname, price, _cost = random.choice(PRODUCTS)
            code_c, cust = random.choice(CUSTOMERS)
            qty = random.randint(1, 12) if code.startswith("ZS") else random.randint(10, 60)
            order_date = at(day, random.randint(8, 17), random.choice([0, 12, 25, 37, 45, 58]))
            lead = random.randint(5, 25)
            planned = at(order_date + timedelta(days=lead), random.randint(9, 17))

            orders.append(
                {
                    "order_no": f"SO-2026{month:02d}-{seq:04d}",
                    "customer_code": code_c,
                    "customer_name": cust,
                    "material_code": code,
                    "material_name": pname,
                    "qty": qty,
                    "unit_price": price,
                    "amount": round(qty * price, 2),
                    "order_date": fmt_dt(order_date),
                    "planned_ship_date": fmt_dt(planned),
                    "status": "未发货",  # 稍后由出库记录推导
                    "sales_owner": random.choice(SUBMITTERS),
                    "updated_at": fmt_dt(order_date + timedelta(hours=random.randint(2, 60))),
                }
            )
    return orders


def add_anchor_orders(orders: list[dict]) -> None:
    """锚定业务时点前后的确定性样本，保证演示每天都有东西可看。"""
    # 今日计划发货、但尚未发（08:30 还没到发货时间）
    for hour, minute in [(9, 0), (11, 30), (15, 0)]:
        o = random.choice([x for x in orders if x["order_date"] < "2026-09-01"])
        o["planned_ship_date"] = fmt_dt(datetime(2026, 9, 16, hour, minute, tzinfo=None))
    # 昨日应发未发（逾期未发，演示「计划发货但没发」）
    late = [x for x in orders if x["planned_ship_date"] < "2026-09-10" and x["status"] == "未发货"]
    for o in random.sample(late, 5):
        o["planned_ship_date"] = fmt_dt(datetime(2026, 9, 15, 10, 0))


def build_shipments(orders: list[dict]) -> list[dict]:
    """出库记录决定订单状态，日期一律不得晚于业务时点。"""
    shipments: list[dict] = []
    seq = 0
    for o in orders:
        planned = parse_dt(o["planned_ship_date"])
        if planned > BIZ_NOW:
            o["status"] = "未发货"
            continue
        roll = random.random()
        if roll >= 0.84:
            o["status"] = "未发货"  # 到期未发（含部分逾期，构成「待发货」）
            continue

        drift = random.randint(-5, 6)
        ship_dt = at(planned + timedelta(days=drift), random.randint(8, 17), random.choice([0, 20, 40]))
        if ship_dt > BIZ_NOW:  # 不可能未来已发货
            ship_dt = at(BIZ_NOW - timedelta(days=1), random.randint(9, 17))
        if ship_dt < parse_dt(o["order_date"]):
            ship_dt = parse_dt(o["order_date"]) + timedelta(days=1)

        partial = roll >= 0.76
        shipped_qty = max(1, o["qty"] // 2) if partial else o["qty"]

        seq += 1
        shipments.append(
            {
                "shipment_no": f"DN-2026-{seq:05d}",
                "order_no": o["order_no"],
                "qty": shipped_qty,
                "warehouse": random.choice(["成品一库", "成品二库", "中转库"]),
                "status": "已出库",
                "ship_date": fmt_dt(ship_dt),
                "carrier": random.choice(["德邦物流", "中铁快运", "本地车队"]),
                "updated_at": fmt_dt(ship_dt + timedelta(hours=random.randint(1, 20))),
            }
        )
        if partial and o["qty"] - shipped_qty > 0:
            seq += 1
            shipments.append(
                {
                    "shipment_no": f"DN-2026-{seq:05d}",
                    "order_no": o["order_no"],
                    "qty": o["qty"] - shipped_qty,
                    "warehouse": "成品一库",
                    "status": "待出库",
                    "ship_date": None,
                    "carrier": None,
                    "updated_at": fmt_dt(BIZ_NOW - timedelta(days=1)),
                }
            )
        o["status"] = "部分发货" if partial else "已发货"

    # 昨日有出库，保证「按统计日」看昨天有数据
    shipped_yesterday = [
        s for s in shipments if s["ship_date"] and parse_dt(s["ship_date"]).date() == datetime(2026, 9, 15).date()
    ]
    if len(shipped_yesterday) < 4:
        pool = [s for s in shipments if s["ship_date"] and parse_dt(s["ship_date"]) < datetime(2026, 9, 10)]
        for s in random.sample(pool, 4 - len(shipped_yesterday)):
            base = at(datetime(2026, 9, 15), random.randint(9, 17), random.choice([0, 30]))
            s["ship_date"] = fmt_dt(base)
            s["updated_at"] = fmt_dt(base + timedelta(hours=2))

    return shipments


def build_gl_entries() -> tuple[list[dict], list[dict]]:
    """财务凭证 + 结账状态。8 月做成「营收涨、成本涨更快 → 利润下滑」。"""
    entries: list[dict] = []
    closes: list[dict] = []
    seq = 0

    revenue_plan = {3: 6_200_000, 4: 6_650_000, 5: 7_050_000, 6: 7_400_000, 7: 8_114_000, 8: 8_590_000, 9: 5_100_000}
    cost_ratio = {3: 0.700, 4: 0.703, 5: 0.706, 6: 0.709, 7: 0.712, 8: 0.786, 9: 0.790}

    for month, base in revenue_plan.items():
        revenue = base * random.uniform(0.995, 1.005)
        cost = revenue * cost_ratio[month]
        lines = [
            ("6001", "主营业务收入", "贷", revenue),
            ("6401", "主营业务成本", "借", cost),
            ("6601", "销售费用", "借", revenue * random.uniform(0.050, 0.052)),
            ("6602", "管理费用", "借", 683_000 * random.uniform(0.995, 1.005)),
            ("6603", "研发费用", "借", 415_000 * random.uniform(0.995, 1.005)),
            ("6604", "财务费用", "借", 89_000 * random.uniform(0.98, 1.02)),
        ]
        last_day = 15 if month == 9 else 28
        for code, name, direction, amount in lines:
            seq += 1
            entries.append(
                {
                    "voucher_no": f"VCH-2026{month:02d}-{seq:04d}",
                    "period": f"2026-{month:02d}",
                    "account_code": code,
                    "account_name": name,
                    "direction": direction,
                    "amount": round(amount, 2),
                    "posting_date": f"2026-{month:02d}-{last_day:02d}",
                    "dept": random.choice(["销售部", "生产部", "财务部", "研发部"]),
                    "updated_at": fmt_dt(BIZ_NOW - timedelta(days=30 - month)),
                }
            )
        closed = month <= 8
        closes.append(
            {
                "period": f"2026-{month:02d}",
                "status": "已结账" if closed else "未结账",
                "closed_at": fmt_dt(datetime(2026, month + 1, 3, 16, 0)) if closed else None,
                "closed_by": "财务共享中心" if closed else None,
            }
        )
    return entries, closes


# ============================================================
# MES
# ============================================================


def build_mes(orders: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """工单状态由「订单是否已发货」推导：已发货的绝大多数已完工。"""
    wos: list[dict] = []
    operations: list[dict] = []
    inspections: list[dict] = []
    wo_seq = op_seq = insp_seq = 0

    for o in orders:
        shipped = o["status"] in ("已发货", "部分发货")
        if shipped:
            # 已发货的订单：工单几乎必然已完工。
            # 跨源冲突是极少数的「真异常」，留到 inject_dirty 里受控注入，
            # 否则异常被稀释成噪音，演示时看不出哪条才是真的脏数据。
            status = "已完工"
            skip = False
        else:
            roll = random.random()
            status = "已完工" if roll < 0.26 else ("在制" if roll < 0.78 else "未开工")
            skip = random.random() < 0.10
        if skip:
            continue

        wo_seq += 1
        wo_no = f"WO-2026-{wo_seq:05d}"
        planned_start = at(parse_dt(o["order_date"]) + timedelta(days=2), 8)
        planned_end = at(parse_dt(o["planned_ship_date"]) - timedelta(days=2), 17)
        if planned_end <= planned_start:
            planned_end = planned_start + timedelta(days=4)
        actual_end = None
        if status == "已完工":
            actual_end = at(planned_end + timedelta(days=random.randint(-2, 4)), random.randint(9, 18))
            if actual_end > BIZ_NOW:
                actual_end = at(BIZ_NOW, 7)

        wos.append(
            {
                "wo_no": wo_no,
                "order_no": o["order_no"],
                "material_code": o["material_code"],
                "qty": o["qty"],
                "workshop": random.choice(["一车间", "二车间", "装配车间"]),
                "status": status,
                "planned_start": fmt_dt(planned_start),
                "planned_end": fmt_dt(planned_end),
                "actual_start": fmt_dt(planned_start + timedelta(days=random.randint(-1, 2)))
                if status != "未开工"
                else None,
                "actual_end": fmt_dt(actual_end),
                "updated_at": fmt_dt(BIZ_NOW - timedelta(days=random.randint(0, 40))),
            }
        )

        op_count = 5 if status == "已完工" else random.randint(1, 4)
        cursor = planned_start
        for idx, op_name in enumerate(OPS[:op_count], start=1):
            op_seq += 1
            dur = timedelta(days=random.randint(1, 3))
            if status == "已完工":
                op_status, start_dt, end_dt = "已完成", cursor, cursor + dur
            elif status == "在制" and idx == op_count:
                op_status, start_dt, end_dt = "进行中", cursor, None
            elif status == "在制":
                op_status, start_dt, end_dt = "已完成", cursor, cursor + dur
            else:
                op_status, start_dt, end_dt = "未开始", None, None
            operations.append(
                {
                    "op_id": f"OP-2026-{op_seq:06d}",
                    "wo_no": wo_no,
                    "seq": idx,
                    "op_name": op_name,
                    "status": op_status,
                    "start_time": fmt_dt(start_dt),
                    "end_time": fmt_dt(end_dt),
                    "operator": random.choice(["马强", "许伟", "韩雪", "付晨", "崔志"]),
                    "updated_at": fmt_dt(BIZ_NOW - timedelta(days=random.randint(0, 35))),
                }
            )
            cursor = cursor + dur + timedelta(hours=4)

        if status == "已完工":
            insp_seq += 1
            result = "合格" if random.random() < 0.92 else "不合格"
            insp_dt = at((actual_end or planned_end) + timedelta(hours=random.randint(2, 24)), random.randint(9, 18))
            if insp_dt > BIZ_NOW:
                insp_dt = at(BIZ_NOW, 7, 30)
            inspections.append(
                {
                    "insp_no": f"QC-2026-{insp_seq:05d}",
                    "wo_no": wo_no,
                    "order_no": o["order_no"],
                    "insp_time": fmt_dt(insp_dt),
                    "result": result,
                    "defect_qty": 0 if result == "合格" else random.randint(1, 3),
                    "inspector": random.choice(["何方", "罗静", "宋涛"]),
                    "updated_at": fmt_dt(insp_dt + timedelta(hours=2)),
                }
            )
    return wos, operations, inspections


# ============================================================
# OA
# ============================================================


def build_approvals(orders: list[dict]) -> list[dict]:
    """审批：历史已办结、近期待办。待办数量可控，异常单列。"""
    approvals: list[dict] = []
    order_nos = [o["order_no"] for o in orders if o["status"] != "未发货"] or [o["order_no"] for o in orders]
    seq = 0

    def make(
        submitted: datetime,
        status: str,
        closed_at: datetime | None,
        force_due: datetime | None = None,
        force_type: tuple[str, int] | None = None,
    ):
        nonlocal seq
        seq += 1
        atype, sla_days = force_type or random.choice(APPROVAL_TYPES)
        due = force_due if force_due else add_workdays(submitted, sla_days)
        return {
            "approval_no": f"OA-AP-2026-{seq:05d}",
            "type": atype,
            "title": f"{atype}：{random.choice(PRODUCTS)[1]}",
            "submitter": random.choice(SUBMITTERS),
            "node": random.choice(NODES),
            "approver": random.choice(APPROVERS),
            "submitted_at": fmt_dt(submitted),
            "due_at": fmt_dt(due) if due else None,
            "closed_at": fmt_dt(closed_at),
            "status": status,
            "order_no": random.choice(order_nos) if random.random() < 0.45 else None,
            "amount": round(random.uniform(3000, 480000), 2),
            "updated_at": fmt_dt(closed_at or BIZ_NOW - timedelta(hours=random.randint(1, 200))),
        }

    # 1) 历史已办结（3 月—9 月初）
    for _ in range(150):
        submitted = at(
            datetime(2026, 3, 1) + timedelta(days=random.uniform(0, 180)),
            random.randint(9, 17),
            random.choice([0, 15, 30, 45]),
        )
        if submitted > BIZ_NOW - timedelta(days=3):
            submitted = at(BIZ_NOW - timedelta(days=random.randint(3, 8)), random.randint(9, 16))
        closed = submitted + timedelta(days=random.uniform(0.2, 4))
        if closed > BIZ_NOW:
            closed = BIZ_NOW - timedelta(hours=random.randint(2, 40))
        approvals.append(make(submitted, "已通过" if random.random() < 0.88 else "已驳回", closed))

    # 2) 当前待审批：提交时间落在自身办理时限的前段，
    #    使其自然处于「期限内」，只有受控注入的单子才超时。
    #    否则超时占比过高，真实感消失，演示也看不出重点。
    pending: list[dict] = []
    for _ in range(42):
        force_type = random.choice(APPROVAL_TYPES)
        sla_days = force_type[1]
        submitted = BIZ_NOW - timedelta(days=sla_days * random.uniform(0.05, 0.85))
        submitted = at(submitted, random.randint(9, 17), random.choice([0, 15, 30, 45]))
        # 对齐到工作时间后可能越过业务时点，必须夹回——否则「未来已提交」既不合理，
        # 也会让「当日新增」把还没发生的事情算进去。
        if submitted > BIZ_NOW:
            submitted = BIZ_NOW - timedelta(minutes=random.randint(15, 300))
        pending.append(make(submitted, "审批中", None, force_type=force_type))

    # 3) 当日新增：业务时点之前、今晨提交
    for minute in (5, 12, 20):
        pending.append(make(at(BIZ_NOW, 8, minute), "审批中", None))

    # 4) 当日完成：今天办结的
    for hour in (7, 8):
        submitted = at(BIZ_NOW - timedelta(days=random.randint(1, 3)), random.randint(9, 16))
        approvals.append(make(submitted, "已通过", at(BIZ_NOW, hour, 10)))

    approvals.extend(pending)

    # ---- 注入受控异常 ----
    # 已超时：due 早于业务时点
    forced = random.sample(pending, 9)
    for a in forced:
        a["submitted_at"] = fmt_dt(at(BIZ_NOW - timedelta(days=random.randint(5, 15)), random.randint(9, 16)))
        a["due_at"] = fmt_dt(BIZ_NOW - timedelta(hours=random.randint(3, 80)))
    record_edge("approval_overdue", "审批已超时", [a["approval_no"] for a in forced],
                "due_at 早于业务时点且仍审批中")

    # 即将超时：0 <= due - now < 4h
    rest = [a for a in pending if a not in forced]
    soon = random.sample(rest, 5)
    for a in soon:
        a["due_at"] = fmt_dt(BIZ_NOW + timedelta(hours=random.randint(1, 3), minutes=random.randint(0, 55)))
    record_edge("approval_due_soon", "审批即将超时", [a["approval_no"] for a in soon],
                "距期限不足 4 小时且仍审批中")

    # 缺办理期限
    rest2 = [a for a in pending if a not in forced and a not in soon]
    missing = random.sample(rest2, 3)
    for a in missing:
        a["due_at"] = None
    record_edge("approval_missing_due", "审批缺办理期限", [a["approval_no"] for a in missing],
                "应标注「时限待核实」，不得推算默认期限")

    return approvals


def build_todos() -> list[dict]:
    todos: list[dict] = []
    for i in range(120):
        created = at(BIZ_NOW - timedelta(days=random.uniform(0, 120)), random.randint(8, 17))
        status = random.choice(["进行中", "进行中", "已完成", "已逾期"])
        due = created + timedelta(days=random.randint(2, 15))
        if status == "已逾期":
            due = BIZ_NOW - timedelta(days=random.randint(1, 30))
        todos.append(
            {
                "todo_no": f"OA-TD-2026-{i + 1:05d}",
                "title": f"跟进：{random.choice(['采购到货', '质检整改', '发货协调', '客户回访'])}",
                "owner": random.choice(APPROVERS + SUBMITTERS),
                "dept": random.choice(["采购部", "生产部", "质检部", "销售部"]),
                "status": status,
                "due_at": fmt_dt(due),
                "related_no": random.choice([o for o in [f"SO-2026-0{m}-{random.randint(1, 34):04d}" for m in range(3, 10)]]),
                "created_at": fmt_dt(created),
                "updated_at": fmt_dt(BIZ_NOW - timedelta(days=random.randint(0, 30))),
            }
        )
    return todos


# ============================================================
# 埋脏（受控数量）
# ============================================================


def inject_dirty(orders: list[dict], shipments: list[dict], wos: list[dict]) -> None:
    # 1) 重复主键
    src = random.choice(orders)
    dup = dict(src)
    dup["qty"] = (src["qty"] or 0) + 2
    dup["amount"] = round(dup["qty"] * src["unit_price"], 2)
    dup["updated_at"] = fmt_dt(BIZ_NOW - timedelta(days=1))
    orders.append(dup)
    record_edge("duplicate_key", "订单主键重复", [dup["order_no"]], "同一 order_no 出现两行，需去重并说明")

    # 2) 数量为空
    nulls = random.sample(orders[:-1], 2)
    for o in nulls:
        o["qty"] = None
        o["amount"] = None
    record_edge("null_value", "订单数量缺失", [o["order_no"] for o in nulls], "不得补值，应标「待核实」")

    # 3) 跨源冲突：已出库但工单未完工
    wo_map = {w["order_no"]: w for w in wos}
    shipped_orders = [s["order_no"] for s in shipments if s["status"] == "已出库"]
    candidates = [ono for ono in shipped_orders if ono in wo_map and wo_map[ono]["status"] == "已完工"]
    forced = random.sample(candidates, min(8, len(candidates)))
    for ono in forced:
        wo_map[ono]["status"] = "在制"
        wo_map[ono]["actual_end"] = None
    record_edge("cross_source_conflict", "ERP 已出库但 MES 未完工", forced,
                "双值并列并标「待核实」，不得自动裁决")

    # 4) 关联不明：已出库但无工单（删掉其工单）
    orphans = [ono for ono in shipped_orders if ono in wo_map and ono not in forced][:6]
    orphan_set = set(orphans)
    wos[:] = [w for w in wos if w["order_no"] not in orphan_set]
    record_edge("orphan_source", "订单无对应工单", orphans, "关联不明需说明影响，不得静默丢弃")

    # 5) 业务时点之后
    out_range = []
    for i in range(4):
        d = at(datetime(2026, 9, 18 + i * 2), 10)
        no = f"SO-2026-10-{i + 1:04d}"
        orders.append(
            {
                "order_no": no,
                "customer_code": "C001",
                "customer_name": "华北矿业集团",
                "material_code": "ZS-1230",
                "material_name": "直线振动筛 1230",
                "qty": 2,
                "unit_price": 186000.0,
                "amount": 372000.0,
                "order_date": fmt_dt(d),
                "planned_ship_date": fmt_dt(d + timedelta(days=20)),
                "status": "未发货",
                "sales_owner": "刘洋",
                "updated_at": fmt_dt(d),
            }
        )
        out_range.append(no)
    record_edge("out_of_range", "业务时点之后的数据", out_range,
                "业务时点 2026-09-16 08:30 之后，不计入当期统计，但要能被发现")


# ============================================================
# 写盘
# ============================================================


def write_docs(out: Path, counts: dict[str, int]) -> None:
    folder_doc = f"""# 00 文件夹说明（仿真数据包）

> 由 `scripts/gen_dataset.py` 生成，随机种子 `{SEED}`，结果可复现。
> 覆盖期间：2026 年 3 月 — 9 月　|　统一业务时点：**2026-09-16 08:30（北京时间）**

## 目录

```
data/
├─ erp/     order / shipment / gl_entry / period_close
├─ mes/     work_order / operation / inspection
├─ oa/      approval / todo
├─ 00_文件夹说明.md
├─ 交付与审批办理说明.md      ← 口径唯一依据
├─ 经营管理数据包_查阅版.xlsx
└─ _manifest.json            ← 行数、埋点、**报表期望值**
```

## 行数

| 文件 | 行数 |
|---|---|
""" + "\n".join(f"| `{k}` | {v} |" for k, v in counts.items()) + """

## 字段约定

- 时间均为北京时间，ISO 格式带 `+08:00`；
- `updated_at` 为该行最后变更时间，用于「展示数据时间」；
- 关联键：ERP 与 MES 经 `order_no` 关联；OA 审批的 `order_no` 可选；
- 状态均为中文，口径以《交付与审批办理说明》为准。

## 数据是「推导」出来的，不是各自随机

- 订单 `status` 由出库记录推导（有出库=已发货/部分发货，无出库=未发货）；
- 工单 `status` 由订单是否已发货推导（已发货的绝大多数已完工）；
- 出库日期一律不晚于业务时点。

因此本包的异常是**少数真异常**，而不是随机噪音。

## 故意保留的脏数据（不要清洗掉）

见 `_manifest.json` 的 `edge_cases`。处理原则：
1. 缺失值**不补值**，标「待核实」；
2. 跨源冲突**不裁决**，双值并列；
3. 重复主键去重并说明依据；
4. 业务时点之后的数据不计入当期，但要能被发现。
"""
    (out / "00_文件夹说明.md").write_text(folder_doc, encoding="utf-8")

    rule_doc = """# 交付与审批办理说明（口径唯一依据）

> **发生冲突时一律以本文件为准。** 这是「规则」，不是「数据」。

## 一、发货相关

### 1.1 已发货
以 **ERP 出库状态 = 「已出库」** 为准。MES 完工状态、质检结论**均不作为发货依据**。

### 1.2 计划发货
按订单 `planned_ship_date`（承诺发货日）归集，**不按订单创建日**。

### 1.3 当前可发货
同时满足：① MES 工单状态 = 已完工；② 存在该工单质检记录且 `result = 合格`；
③ ERP 尚未产生「已出库」记录。

### 1.4 待核实
出现任一情形，该订单标「待核实」，**不得自动裁决、不得取其一**：
- ERP 已出库，但 MES 工单非「已完工」；
- ERP 已出库，但系统中无对应工单；
- 关键数量字段为空。

「待核实」仍计入总数，但在明细与汇总中单列。

### 1.5 越界数据
`order_date` 晚于业务时点（2026-09-16 08:30）的记录视为尚未发生，
不计入当期统计，但需提示其存在。

---

## 二、审批时限

### 2.1 办理期限
- 由 `due_at` 直接给出，**不得自行推算**；
- `due_at` 为空 → 标 **「时限待核实」**，不计入超时统计，单列展示。

### 2.2 分级（基于业务时点，非系统当前时间）

| 等级 | 判定 |
|---|---|
| 已超时 | `due_at < 业务时点` 且状态为「审批中」 |
| 即将超时 | `0 ≤ due_at − 业务时点 < 4 小时` 且状态为「审批中」 |
| 正常 | 其余「审批中」 |
| 已办结 | 状态为「已通过」或「已驳回」 |

### 2.3 当日
「当日新增」= `submitted_at` 落在业务时点所在自然日（00:00—24:00）。
「当日完成」= 本自然日内 `closed_at` 非空。

---

## 三、利润

### 3.1 只统计已结账月份
以 `period_close.status = 「已结账」` 为准。未结账月份不得出现在月报中，
查询未结账月份应明确拒绝并说明原因。

### 3.2 科目映射

| 指标 | 科目 |
|---|---|
| 营业收入 | 6001 主营业务收入 |
| 营业成本 | 6401 主营业务成本 |
| 经营费用 | 6601 + 6602 + 6603 + 6604 |
| 经营利润 | 营业收入 − 营业成本 − 经营费用 |

### 3.3 变动说明
比较本月与上月时，必须把利润变化**分解到科目**，说明各科目贡献，
并追溯至凭证号，不得只给结论。

---

## 四、通用原则
1. **不补值**；2. **不裁决**；3. **可追溯**（文件 / 行 / 单号）；4. **标时间**。
"""
    (out / "交付与审批办理说明.md").write_text(rule_doc, encoding="utf-8")


def compute_expectations(data_dir: Path) -> dict:
    """用 DuckDB 算出报表应有的数字，供 P2 做回归断言。"""
    import duckdb

    con = duckdb.connect()
    d = data_dir.as_posix()
    biz = "2026-09-16 08:30:00+08"

    def scalar(sql: str):
        return con.execute(sql).fetchone()[0]

    def rows(sql: str):
        return con.execute(sql).fetchall()

    order = f"read_json_auto('{d}/erp/order.json')"
    ship = f"read_json_auto('{d}/erp/shipment.json')"
    wo = f"read_json_auto('{d}/mes/work_order.json')"
    insp = f"read_json_auto('{d}/mes/inspection.json')"
    gl = f"read_json_auto('{d}/erp/gl_entry.json')"
    ap = f"read_json_auto('{d}/oa/approval.json')"

    ops = {}
    for label, day in (("2026-09-16", "2026-09-16"), ("2026-09-15", "2026-09-15")):
        ops[label] = {
            "planned_ship_orders": scalar(
                f"SELECT COUNT(*) FROM {order} WHERE CAST(planned_ship_date AS DATE) = DATE '{day}'"
            ),
            "shipped_orders": scalar(
                f"""SELECT COUNT(DISTINCT order_no) FROM {ship}
                    WHERE status = '已出库' AND CAST(ship_date AS DATE) = DATE '{day}'"""
            ),
            "finished_passed_cumulative": scalar(
                f"""SELECT COUNT(DISTINCT w.order_no) FROM {wo} w
                    WHERE w.status = '已完工'
                      AND EXISTS (SELECT 1 FROM {insp} i
                                  WHERE i.wo_no = w.wo_no AND i.result = '合格')"""
            ),
            "finished_passed_on_day": scalar(
                f"""SELECT COUNT(DISTINCT w.order_no) FROM {wo} w
                    WHERE w.status = '已完工'
                      AND CAST(w.actual_end AS DATE) = DATE '{day}'
                      AND EXISTS (SELECT 1 FROM {insp} i
                                  WHERE i.wo_no = w.wo_no AND i.result = '合格')"""
            ),
        }

    ops["verify_pending_orders"] = scalar(
        f"""SELECT COUNT(DISTINCT s.order_no) FROM {ship} s
            LEFT JOIN {wo} w ON w.order_no = s.order_no
            WHERE s.status = '已出库' AND (w.order_no IS NULL OR w.status <> '已完工')"""
    )
    ops["ready_to_ship_orders"] = scalar(
        f"""SELECT COUNT(DISTINCT w.order_no) FROM {wo} w
            WHERE w.status = '已完工'
              AND EXISTS (SELECT 1 FROM {insp} i
                          WHERE i.wo_no = w.wo_no AND i.result = '合格')
              AND NOT EXISTS (SELECT 1 FROM {ship} s
                              WHERE s.order_no = w.order_no AND s.status = '已出库')"""
    )
    ops["out_of_range_orders"] = scalar(
        f"SELECT COUNT(*) FROM {order} WHERE CAST(order_date AS TIMESTAMPTZ) > TIMESTAMPTZ '{biz}'"
    )

    approval = {
        "new_today": scalar(
            f"""SELECT COUNT(*) FROM {ap}
                WHERE CAST(submitted_at AS DATE) = DATE '2026-09-16'"""
        ),
        "closed_today": scalar(
            f"""SELECT COUNT(*) FROM {ap}
                WHERE closed_at IS NOT NULL AND CAST(closed_at AS DATE) = DATE '2026-09-16'"""
        ),
        "pending": scalar(f"SELECT COUNT(*) FROM {ap} WHERE status = '审批中'"),
        "overdue": scalar(
            f"""SELECT COUNT(*) FROM {ap} WHERE status = '审批中'
                AND due_at IS NOT NULL
                AND CAST(due_at AS TIMESTAMPTZ) < TIMESTAMPTZ '{biz}'"""
        ),
        "due_soon": scalar(
            f"""SELECT COUNT(*) FROM {ap} WHERE status = '审批中'
                AND due_at IS NOT NULL
                AND CAST(due_at AS TIMESTAMPTZ) >= TIMESTAMPTZ '{biz}'
                AND CAST(due_at AS TIMESTAMPTZ) - TIMESTAMPTZ '{biz}' < INTERVAL 4 HOUR"""
        ),
        "due_unknown": scalar(
            f"SELECT COUNT(*) FROM {ap} WHERE status = '审批中' AND due_at IS NULL"
        ),
    }

    profit = {}
    for period in ("2026-07", "2026-08"):
        rev = scalar(f"SELECT SUM(amount) FROM {gl} WHERE period='{period}' AND account_code='6001'")
        cost = scalar(f"SELECT SUM(amount) FROM {gl} WHERE period='{period}' AND account_code='6401'")
        exp = scalar(
            f"""SELECT SUM(amount) FROM {gl} WHERE period='{period}'
                AND account_code IN ('6601','6602','6603','6604')"""
        )
        profit[period] = {
            "revenue": round(rev, 2),
            "cost": round(cost, 2),
            "expense": round(exp, 2),
            "profit": round(rev - cost - exp, 2),
        }
    profit["delta_profit"] = round(profit["2026-08"]["profit"] - profit["2026-07"]["profit"], 2)

    con.close()
    return {"business_now": biz, "ops": ops, "approval": approval, "profit": profit}


def main() -> None:
    ap_ = argparse.ArgumentParser()
    ap_.add_argument("--out", default="packs/default/data")
    args = ap_.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    random.seed(SEED)

    orders = build_orders()
    add_anchor_orders(orders)
    shipments = build_shipments(orders)
    gl_entries, period_close = build_gl_entries()
    wos, operations, inspections = build_mes(orders)
    approvals = build_approvals(orders)
    todos = build_todos()
    inject_dirty(orders, shipments, wos)

    tables = {
        "order": orders,
        "shipment": shipments,
        "gl_entry": gl_entries,
        "period_close": period_close,
        "work_order": wos,
        "operation": operations,
        "inspection": inspections,
        "approval": approvals,
        "todo": todos,
    }
    paths = {
        "order": out / "erp" / "order.json",
        "shipment": out / "erp" / "shipment.json",
        "gl_entry": out / "erp" / "gl_entry.json",
        "period_close": out / "erp" / "period_close.json",
        "work_order": out / "mes" / "work_order.json",
        "operation": out / "mes" / "operation.json",
        "inspection": out / "mes" / "inspection.json",
        "approval": out / "oa" / "approval.json",
        "todo": out / "oa" / "todo.json",
    }
    for name, p in paths.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(tables[name], ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    import pandas as pd

    with pd.ExcelWriter(out / "经营管理数据包_查阅版.xlsx", engine="openpyxl") as writer:
        for name, rows_ in tables.items():
            if rows_:
                pd.DataFrame(rows_).to_excel(writer, sheet_name=name[:31], index=False)

    counts = {p.relative_to(out).as_posix(): len(tables[n]) for n, p in paths.items()}
    write_docs(out, counts)

    expectations = compute_expectations(out)

    manifest = {
        "seed": SEED,
        "business_now": fmt_dt(BIZ_NOW),
        "period": {"start": "2026-03-01", "end": "2026-09-15"},
        "counts": counts,
        "edge_cases": EDGE_CASES,
        "expectations": expectations,
        "note": "expectations 是报表应有的数字，P2 可直接作为回归断言",
    }
    (out / "_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )

    print(f"生成完成：{out}")
    print(f"共 {len(counts)} 个文件 / {sum(counts.values())} 行\n")
    for k, v in counts.items():
        print(f"  {k:32s} {v:6d}")
    print(f"\n埋点 {len(EDGE_CASES)} 类：")
    for e in EDGE_CASES:
        print(f"  {e['kind']:26s} {len(e['refs']):3d} 条  {e['note']}")
    print("\n报表期望值：")
    print(json.dumps(expectations, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()