"""一键演示剧本：把评审要看的东西按顺序跑一遍。

为什么要做成脚本
----------------
现场 6 小时，演示只有几分钟。如果靠临场敲命令，一定会漏步骤、顺序乱、
或者在某一步卡住时慌。把剧本固化下来，**演示本身变成可复现的**。

剧本按领域包分两套（用包里声明的能力判断，不写死包名）：

* 默认包（企业运营）：三张报表 · 快车道 · 权限拒绝 · HITL · 时钟 · 数据重取；
* 万新电气（生产运营）：**补报 → 审签 → 回查正式版 → 冻结验证 → 越权拦截**。

两套共用同一批渲染函数（`_rule` / `_kv` / `_metrics`），
剧本只负责「按什么顺序、用什么身份、问什么问题」。
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from core.clock import build_clock
from core.config import Settings, get_settings
from data.pack import PackSpec
from services.asker import answer_question
from services.session import Session, open_session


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


def _value(report: dict, metric_id: str) -> Any:
    """从报表 dict 里取一个指标值（取不到返回 None）。"""
    for sec in report.get("sections", []):
        for m in sec.get("metrics", []):
            if m["metric_id"] == metric_id:
                return m["value"]
    return None


def _num(value: Any) -> str:
    """把 9.0 这类浮点显示成 9，避免「已通过 9.0 / 应报 10.0」的别扭写法。"""
    if value is None:
        return "—"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


@contextmanager
def _opened(role: str, settings: Settings, clock) -> Iterator[Session]:
    """按身份开一次会话，用完即关（引擎与视图都是进程内资源）。"""
    session = open_session(role_id=role, settings=settings, clock=clock)
    try:
        yield session
    finally:
        session.close()


def _declares_daily_report(pack: PackSpec) -> bool:
    """包内是否声明了日报（补报/审签）能力。

    用能力判定而不是 `pack.name == "wx"`：换一个同样有日报的包，
    剧本仍然自动切到「补报 → 审签 → 回查」这条主线。
    """
    return any("daily.read" in r.scopes for r in pack.roles)


def run_demo(*, with_agent: bool = True, pause: bool = False) -> int:
    settings = get_settings()
    clock = build_clock(settings.business_now)
    pack = PackSpec.load(settings.pack_dir)

    if _declares_daily_report(pack):
        return _run_daily_scenario(settings, clock)
    return _run_default_scenario(settings, clock, with_agent=with_agent)


# ==========================================================================
# 默认包：三张报表 + 快车道 + 权限 + HITL + 时钟 + 数据重取
# ==========================================================================


def _run_default_scenario(settings: Settings, clock, *, with_agent: bool = True) -> int:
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


# ==========================================================================
# 万新电气：补报 → 审签 → 回查正式版 → 冻结验证 → 越权拦截
# ==========================================================================


def _run_daily_scenario(settings: Settings, clock) -> int:
    """生产运营主线：一天一线缺报 → 补报 → 主管审签 → 管理回查正式版。

    日期与数量取自演示素材（12-02 A 线缺报），不是硬编码的期望结果：
    每一步都现算并打印，数字对不上会立刻看出来。
    """
    from semantic.policy import PermissionDenied
    from services.daily_report import STATUS_LABEL, DailyReportWriter, describe_draft
    from services.publish import Publisher

    period = clock.business_date()  # 周内任意一天，报表自动归到本周一~周日
    fill = {
        "date": "2026-12-02",
        "line_id": "A",
        "planned_qty": 612,
        "completed_qty": 598,
        "inspected_qty": 566,
        "qualified_qty": 549,
    }

    with _opened("supervisor", settings, clock) as sup:
        # ---------- 1. 口径与环境 ----------
        _rule("1. 业务时点与数据")
        _kv("企业", sup.pack.display_name)
        _kv("身份", f"{sup.policy.label}（{sup.policy.role_id}）")
        _kv("业务时点", sup.ctx.as_of)
        _kv("数据截至", sup.engine.data_time())
        _kv("数据版本", sup.engine.data_version())
        _kv("领域包", sup.pack.name)
        print("\n  说明：业务时点由领域包给定，所有「本周/上周」都相对它换算。")

        # ---------- 2. 补报前的统一周报 ----------
        _rule("2. 补报前的统一周报（主管看实时数，可据此签发）")
        before = _weekly(sup.ctx, period)
        print(f"\n  【{before['title']}】")
        _metrics(before, limit=8)
        for w in before.get("warnings", []):
            print(f"  ! {w}")

    # ---------- 3. 补报 ----------
    _rule("3. 补报 12-02 A 线（填报员身份，只能动本线）")
    with _opened("line_a", settings, clock) as line_a:
        writer = DailyReportWriter(
            line_a.ctx.storage, clock, line_a.policy, line_a.engine
        )
        current = writer.get(date=fill["date"], line_id=fill["line_id"])
        status = (current or {}).get("status")
        if status is None:
            draft = writer.draft(**fill, note="演示补报：12-02 A 线缺报")
            print()
            print(describe_draft(draft))
            receipt = writer.submit(date=fill["date"], line_id=fill["line_id"])
            print()
            _kv("提交", f"{receipt.report_id} → {STATUS_LABEL.get(receipt.status)}")
        elif status == "draft":
            receipt = writer.submit(date=fill["date"], line_id=fill["line_id"])
            _kv("提交", f"{receipt.report_id} → {STATUS_LABEL.get(receipt.status)}")
        else:
            _kv(
                "跳过",
                f"{fill['date']} A 线已存在日报（{STATUS_LABEL.get(status, status)}），"
                "无需重复补报",
            )

    # ---------- 4. 主管审签 ----------
    _rule("4. 主管审核并签发正式版（统一周报冻结为 v1）")
    with _opened("supervisor", settings, clock) as sup:
        receipt = DailyReportWriter(
            sup.ctx.storage, clock, sup.policy, sup.engine
        ).approve(date=fill["date"], line_id=fill["line_id"])
        _kv(
            "审核",
            f"{receipt.report_id} → {STATUS_LABEL.get(receipt.status)}（{receipt.message}）",
        )

    with _opened("supervisor", settings, clock) as sup:
        live = _weekly(sup.ctx, period)
        print(f"\n  【{live['title']}】")
        _metrics(live, limit=8)
        for w in live.get("warnings", []):
            print(f"  ! {w}")

        info = Publisher(sup.ctx).publish(
            kind="week", period_value=period, note="演示：补报后签发统一周报"
        )
        print()
        _kv(
            "签发",
            f"{info['period_key']} 正式版 v{info['version']} · "
            f"发布人 {info['publisher']} · {info['published_at']}",
        )
        _kv("结果", info["message"])

    # ---------- 5. 管理者回查正式版 ----------
    _rule("5. 管理人员回查正式版（只读已发布快照，不重算）")
    with _opened("manager", settings, clock) as mgr:
        published = Publisher(mgr.ctx).view(kind="week", period_value=period)
        data = published.to_dict()
        print(f"\n  【{data['title']}】  快照 {published.snapshot_id}")
        _metrics(data, limit=8)
        for w in data.get("warnings", []):
            print(f"  ! {w}")

    # ---------- 6. 冻结语义 ----------
    _rule("6. 签发后数据继续变化，正式版不变（冻结语义）")
    with _opened("supervisor", settings, clock) as sup:
        receipt = DailyReportWriter(
            sup.ctx.storage, clock, sup.policy, sup.engine
        ).approve(date="2026-12-03", line_id="A")
        _kv("补审 12-03 A", f"{STATUS_LABEL.get(receipt.status)}（{receipt.message}）")

    with _opened("supervisor", settings, clock) as sup:
        live2 = _weekly(sup.ctx, period)
        _kv(
            "实时（主管）",
            f"已通过 {_num(_value(live2, 'approved_reports'))} / "
            f"应报 {_num(_value(live2, 'required_days'))}",
        )
    with _opened("manager", settings, clock) as mgr:
        still = Publisher(mgr.ctx).view(kind="week", period_value=period).to_dict()
        _kv(
            "正式版（管理）",
            f"已通过 {_num(_value(still, 'approved_reports'))} / "
            f"应报 {_num(_value(still, 'required_days'))}",
        )
    print("\n  说明：正式版保留签发时的数字；后续补报/审核只改实时数，不改已发布版本。")

    # ---------- 7. 越权拦截 ----------
    _rule("7. 越权拦截（页面/接口/智能体同一套判定）")
    with _opened("manager", settings, clock) as mgr:
        try:
            DailyReportWriter(mgr.ctx.storage, clock, mgr.policy, mgr.engine).get(
                date=fill["date"], line_id=fill["line_id"]
            )
        except PermissionDenied as exc:
            print(f"\n  管理人员读原始日报：拒绝 → {exc}")
        try:
            Publisher(mgr.ctx).publish(kind="week", period_value=period)
        except PermissionDenied as exc:
            print(f"  管理人员签发正式版：拒绝 → {exc}")

    with _opened("line_b", settings, clock) as line_b:
        try:
            DailyReportWriter(line_b.ctx.storage, clock, line_b.policy, line_b.engine).draft(
                **fill
            )
        except PermissionDenied as exc:
            print(f"  B 线身份补报 A 线：拒绝 → {exc}")

    with _opened("supervisor", settings, clock) as sup:
        # 只报库里实际有的条数，不写「全部越权都已留痕」这种无法自证的话
        with sup.ctx.storage.connect() as conn:
            denials = conn.execute(
                "SELECT COUNT(*) FROM audit_log WHERE event = 'permission.denied'"
            ).fetchone()[0]
        _kv("审计留痕", f"permission.denied 共 {denials} 条")
    print("\n  说明：拒绝来自服务层的 require()，不是页面隐藏按钮；产线越权在服务层直接留痕，")
    print("        页面/接口层的缺权限拒绝由 api.audit 记入同一条时间线。")

    # ---------- 8. 快车道问答 ----------
    _rule("8. 统一周报问答（快车道，零模型调用）")
    with _opened("supervisor", settings, clock) as sup:
        question = "上周的统一周报，计划完成率和检验合格率是多少？"
        ans = answer_question(sup, question, with_agent=False)
        print(f"\n  问：{question}")
        print(f"  路由：{ans.level} → {ans.intent}（{ans.lane}）")
        if ans.data and ans.data.get("sections"):
            _metrics(ans.data, limit=4)
        elif ans.text:
            print("  " + ans.text.replace("\n", "\n  "))

    _rule("演示结束")
    print(
        "  补报 → 审签 → 回查正式版 → 冻结验证 → 越权拦截 → 快车道问答\n"
        "  页面对应操作：主管在「日报补报与审签」里点「签发周报（正式版）」，\n"
        "  管理人员在报表页只会拿到正式版（未发布时明确提示「暂无正式版」）。"
    )
    return 0


def _weekly(ctx, period_value: str) -> dict:
    from reports.period import build_period_report

    return build_period_report(
        ctx, kind="week", period_value=period_value, detail_limit=0
    ).to_dict()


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
