"""一键演示剧本：把评审要看的东西按顺序跑一遍。

为什么要做成脚本
----------------
现场 6 小时，演示只有几分钟。如果靠临场敲命令，一定会漏步骤、顺序乱、
或者在某一步卡住时慌。把剧本固化下来，**演示本身变成可复现的**。

剧本覆盖题面全部关键动作：
1. 业务时点与数据版本（证明「统一时点」）
2. 三张报表（功能分主体）
3. 快车道提问（证明零模型、秒级）
4. Agent 归因（证明多步推理 + 工具调用）
5. 权限拒绝（证明三层一致）
6. 待办起草 + 确认卡（证明 HITL）
7. 推进时钟（验收动作）
8. 改数据源后重问（证明重新取数，不答旧数）
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any

from core.clock import build_clock
from core.config import get_settings
from data.pack import PackSpec
from services.asker import answer_question
from services.session import open_session


def _rule(title: str) -> None:
    print(f"\n{'=' * 64}\n{title}\n{'=' * 64}")


def _kv(label: str, value: Any) -> None:
    print(f"  {label:16s} {value}")


def _metrics(report: dict, limit: int = 6) -> None:
    for sec in report.get("sections", []):
        print(f"  ── {sec['title']}")
        for m in sec.get("metrics", [])[:limit]:
            v = "—" if m["value"] is None else f"{m['value']:,.2f}"
            flag = "" if m.get("status") == "ok" else f"  [{m['status']}]"
            print(f"     {m['name']:22s} {v:>16s} {m.get('unit') or ''}{flag}")


def run_demo(*, with_agent: bool = True, pause: bool = False) -> int:
    settings = get_settings()
    clock = build_clock(settings.business_now)
    pack_dir = settings.pack_dir

    session = open_session(role_id="manager", settings=settings, clock=clock)
    try:
        # ---------- 1. 口径与环境 ----------
        _rule("1. 业务时点与数据")
        _kv("企业", session.pack.display_name)
        _kv("业务时点", session.ctx.as_of)
        _kv("数据截至", session.engine.data_time())
        _kv("数据版本", session.engine.data_version())
        _kv("领域包", session.pack.name)
        print("\n  说明：业务时点是题面给定的固定值，不是系统当前时间。")
        print("       所有「今天/昨天」都相对它换算。")

        # ---------- 2. 三张报表 ----------
        _rule("2. 三张报表")
        from reports.approval_daily import build_approval_daily
        from reports.ops_daily import build_ops_daily
        from reports.profit_monthly import build_profit_monthly, latest_closed_period

        ops = build_ops_daily(session.ctx, detail_limit=0).to_dict()
        print(f"\n  【{ops['title']}】")
        _metrics(ops)

        ap = build_approval_daily(session.ctx, detail_limit=0).to_dict()
        print(f"\n  【{ap['title']}】")
        _metrics(ap)

        period = latest_closed_period(session.ctx)
        profit = build_profit_monthly(session.ctx, period=period).to_dict()
        print(f"\n  【{profit['title']}】")
        _metrics(profit)

        # ---------- 3. 快车道 ----------
        _rule("3. 快车道提问（零模型调用，秒级）")
        for q in ("昨天的发货情况", "审批积压怎么样"):
            ans = answer_question(session, q, with_agent=False)
            lane = ans.lane
            print(f"\n  问：{q}")
            print(f"  路由：{ans.level} → {ans.intent}（{lane}）")
            if ans.data and ans.data.get("sections"):
                _metrics(ans.data, limit=4)
            elif ans.data and ans.data.get("items"):
                print(f"  明细 {len(ans.data['items'])} 条")

        # ---------- 4. 权限拒绝 ----------
        _rule("4. 权限边界（页面/接口/智能体同一套判定）")
        emp = open_session(role_id="employee", actor="刘洋", settings=settings, clock=clock)
        try:
            ans = answer_question(emp, "上个月利润多少")
            print("\n  问（普通员工）：上个月利润多少")
            print(f"  结果：{ans.lane}　{ans.error}")
            print("  说明：这不是「需要 Agent」，是权限不足，且已记入审计。")
        finally:
            emp.close()

        # ---------- 5. 待办起草 ----------
        _rule("5. 待办起草（必须人工确认才写入）")
        from services.oa import OAWriter, describe_draft

        writer = OAWriter(session.ctx.storage, clock, session.policy)
        draft = writer.draft(
            title="核实 SO-202609-0201 发货差异",
            owner="张建国",
            due_at="2026-09-18T18:00:00+08:00",
            requirement="核对 ERP 出库与 MES 工单状态，回复差异原因",
            related_no="SO-202609-0201",
        )
        print()
        print(describe_draft(draft))
        print("\n  说明：此时尚未写入。确认命令：")
        print(f"        agentctl todo confirm {draft.draft_id}")

        # ---------- 6. 推进时钟 ----------
        _rule("6. 推进演示时钟（验收动作）")
        before = clock.timestamp()
        after = clock.advance(hours=8)
        _kv("推进前", before)
        _kv("推进后", after)
        print("\n  说明：所有报表、判定都以此为准，业务代码里禁止直接取系统时间。")

        # ---------- 7. 改数据源后重问 ----------
        _rule("7. 改数据源后重新提问（证明不答旧数）")
        _demo_data_change(pack_dir, settings)

        # ---------- 8. Agent 归因 ----------
        if with_agent:
            _rule("8. Agent 多步归因（十秒级，含工具调用）")
            ans = answer_question(session, "8月利润为什么比7月少这么多")
            print(f"\n  路由：{ans.level} → {ans.intent}")
            print(f"  工具调用 {len(ans.tool_calls)} 次：")
            for c in ans.tool_calls:
                print(f"    · {c['name']}({c['args']})")
            print("\n  回答：")
            print("  " + (ans.text or "").replace("\n", "\n  ")[:1200])
        else:
            _rule("8. Agent 归因（已跳过：--no-agent）")

        _rule("演示结束")
        print("  三张报表 · 快车道 · Agent 归因 · 权限拒绝 · HITL 写入 · 时钟推进 · 数据重取")
        return 0
    finally:
        session.close()


def _demo_data_change(pack_dir: Path, settings) -> None:
    """改一份数据副本，观察 data_version 变化 —— 证明「重新取数」。"""
    from data.engine import DataEngine

    tmp = Path(tempfile.mkdtemp(prefix="packcopy_"))
    try:
        shutil.copytree(pack_dir, tmp / "pack", dirs_exist_ok=True)
        copy = PackSpec.load(tmp / "pack")

        eng1 = DataEngine(copy)
        before = eng1.data_version()
        n1 = eng1.count("erp_order")
        eng1.close()

        # 往订单里加一条
        import json

        target = copy.data_root / "erp" / "order.json"
        rows = json.loads(target.read_text(encoding="utf-8"))
        new = dict(rows[0])
        new["order_no"] = "SO-2026-09-9999"
        new["qty"] = 1
        rows.append(new)
        target.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

        eng2 = DataEngine(copy)
        after = eng2.data_version()
        n2 = eng2.count("erp_order")
        eng2.close()

        print(f"\n  订单行数：{n1} → {n2}")
        print(f"  数据版本：{before} → {after}")
        print(f"  版本已变：{before != after}")
        print("\n  说明：报表与缓存键都含数据版本，所以下次提问一定重新取数，")
        print("        不会把旧结果当成新数据答出来。")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)