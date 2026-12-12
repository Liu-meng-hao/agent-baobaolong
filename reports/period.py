"""周期报表（周报 / 月报）—— 一个 builder 同时支持两种周期。

为什么周与月共用一个 builder
---------------------------
两者的**口径完全相同**，差别只在区间与标题：
  * 周：周一~周日，跨月取整周（题面「统一周报」就是 2026-11-30~12-06，横跨两个月）
  * 月：自然月

若拆成 `build_weekly` / `build_monthly` 两份代码，口径一定会在某次修改中漂移，
而这两个报表恰恰是验收时逐项对数的对象。所以这里只保留一份取数与组装逻辑，
周期由 `kind` 决定，区间由 `semantic/compiler.py` 注入（$period_start/$period_end）。

输出结构（按题面「两组数据分列」）
--------------------------------
  Section「MES 实绩」    计划/完工/检验/合格 + 完成率 + 合格率
  Section「ERP 到期工单」 有效工单数 + 工单量
  Section「覆盖情况」     已通过 / 应报 / 未报 / 未通过审核

三条必须守住的契约
----------------
1. **未报 ≠ 0**：缺报的日期不参与实绩统计，也不补造零值——
   报表里它只出现在「覆盖情况」的未报数里。
2. **比率分母为零显示「不适用」**：`value=None` 且 status=no_data，
   不能显示成 0.00%（那会让「没数据」看起来像「产量为零」）。
3. **部分数据标注**：已通过 < 应报时，报表必须标「部分数据」，
   不能让人拿一份缺了两天的周报当完整周报用。
"""

from __future__ import annotations

import calendar
from datetime import date
from typing import Any

from data.provenance import MetricValue
from reports.base import ReportContext, ReportResult, Section, collect_rules
from semantic.query import QuerySpec, TimeWindow

#: 一次周期报表取的全部指标（顺序即展示顺序）
PERIOD_METRICS = [
    # MES 实绩
    "planned_qty",
    "completed_qty",
    "inspected_qty",
    "qualified_qty",
    "completion_rate",
    "qualified_rate",
    # ERP 到期（与 MES 分列）
    "erp_active_orders",
    "erp_active_order_qty",
    # 覆盖情况
    "approved_reports",
    "required_days",
    "missing_reports",
    "unapproved_reports",
]

MES_METRICS = ["planned_qty", "completed_qty", "inspected_qty", "qualified_qty"]
RATE_METRICS = ["completion_rate", "qualified_rate"]
ERP_METRICS = ["erp_active_orders", "erp_active_order_qty"]
COVER_METRICS = ["approved_reports", "required_days", "missing_reports", "unapproved_reports"]

_KIND_LABEL = {"week": "周报", "month": "月报"}


def build_period_report(
    ctx: ReportContext,
    *,
    kind: str,
    period_value: str,
    line: str | None = None,
    detail_limit: int = 0,
) -> ReportResult:
    """生成周期报表。

    Parameters
    ----------
    kind
        `"week"`（自然周，周一~周日）或 `"month"`（自然月）。
    period_value
        周：周内任意一天 `YYYY-MM-DD`（自动归到该周周一）；
        月：`YYYY-MM`。
    line
        `None` 表示两线合计，`"A"` / `"B"` 表示单线。
    detail_limit
        大于 0 时附缺报与未过审明细，便于现场追问「缺哪几天」。
    """
    if kind not in _KIND_LABEL:
        raise ValueError(f"kind 必须是 week 或 month，收到：{kind!r}")
    if line not in (None, "", "A", "B"):
        raise ValueError(f"产线只能是 A / B 或留空（合计），收到：{line!r}")

    ctx.require("report.read")
    line = _resolve_line(ctx, line)

    window = _window(ctx, kind, period_value)
    spec = QuerySpec(
        metrics=PERIOD_METRICS,
        window=window,
        filters={"line_id": line} if line else {},
    )

    # 必须把 policy 传进编译器：报表路径同样要执行行级过滤（如绑线身份的
    # line_id 收窄）。缺了它，policy.row_filter 不进 WHERE，行过滤在报表路径
    # 形同虚设（产线此前靠 _resolve_line + filters 兜住，但那是补救不是机制）。
    values, _, evidence = ctx.compiler.run(spec, ctx.engine, policy=ctx.policy)
    by_id = {v.metric_id: v for v in values}

    sections = [
        Section(
            title="MES 实绩",
            metrics=_pick(by_id, MES_METRICS + RATE_METRICS),
            note=_mes_note(line),
        ),
        Section(
            title="ERP 到期工单",
            metrics=_pick(by_id, ERP_METRICS),
            note="按交期与产线统计本期 active 工单；与 MES 数量分列，不做合并口径",
        ),
        Section(
            title="覆盖情况",
            metrics=_pick(by_id, COVER_METRICS),
            note="应报数取自应报日历；未报＝应报无日报或只有草稿；"
            "未通过审核＝已提交待审或退回待改",
        ),
    ]

    warnings: list[str] = []
    rows: list[dict[str, Any]] = []
    partial = _is_partial(by_id, warnings)
    warnings.extend(_rate_notes(by_id))

    sections[2].metrics.append(_partial_flag(by_id, evidence, partial))

    if detail_limit > 0:
        detail, detail_warn = _detail_rows(ctx, window, line, detail_limit)
        rows = detail
        warnings.extend(w for w in detail_warn if w not in warnings)

    title = _title(kind, window, line)
    return ReportResult(
        kind=f"{kind}ly" if kind == "week" else "monthly",
        title=title,
        as_of=ctx.as_of,
        data_time=evidence.data_time,
        data_version=evidence.data_version,
        sections=sections,
        rows=rows,
        rules=collect_rules(ctx, PERIOD_METRICS),
        warnings=warnings,
    )


# --------------------------------------------------------------------------
# 窗口
# --------------------------------------------------------------------------


def _resolve_line(ctx: ReportContext, line: str | None) -> str | None:
    """把「请求的产线」收敛到「身份允许的产线」。

    绑线身份（line_a / line_b）的 SQL 里已经有 line_id 过滤，这里再判一次
    不是为了替代它，而是为了让越权请求得到**明确的拒答**，
    而不是静默返回一份空报表——空报表会被误读成「本线没产量」。
    """
    bound = getattr(getattr(ctx, "policy", None), "line", None)
    if not bound:
        return line or None
    if line and line != bound:
        from semantic.policy import PermissionDenied

        # 产线越权不是「缺某个 scope」：scope 记 report.line，具体线放 target。
        # 混进 scope 会让审计把产线越权和权限缺失算成一类。
        raise PermissionDenied(
            "report.line",
            getattr(ctx.policy, "role_id", "?"),
            target=f"{line} 线（本身份只允许看 {bound} 线）",
        )
    return bound


def _window(ctx: ReportContext, kind: str, period_value: str) -> TimeWindow:
    """把 CLI 参数翻译成 TimeWindow。

    周：`period_value` 是周内任意一天（可以是周三），归到周一~周日；
    月：`period_value` 是 YYYY-MM。
    两者都校验格式，避免把 `2026-11` 当日期塞进 week_of 后静默算错周。
    """
    if kind == "week":
        try:
            anchor = date.fromisoformat(period_value)
        except ValueError as exc:
            raise ValueError(
                f"周报需要周内任意一天（YYYY-MM-DD），收到：{period_value!r}"
            ) from exc
        return TimeWindow(kind="week", as_of=ctx.as_of, week_of=anchor.isoformat())

    try:
        year, month = (int(x) for x in period_value.split("-"))
        date(year, month, 1)
    except ValueError as exc:
        raise ValueError(f"月报需要 YYYY-MM，收到：{period_value!r}") from exc
    return TimeWindow(kind="month", as_of=ctx.as_of, period=period_value)


def period_key(kind: str, window: TimeWindow) -> str:
    """周期标识：周用 `2026-W49`，月用 `2026-11`。

    发布版本按它做业务键——补报/重发都落在同一周期上，不会各发各的。
    """
    return window.week_label if kind == "week" else window.stat_period


def window_for(ctx: ReportContext, kind: str, period_value: str) -> TimeWindow:
    return _window(ctx, kind, period_value)


def _bounds(window: TimeWindow) -> tuple[str, str]:
    """周期区间（含首尾），与编译器注入的 $period_start/$period_end 同口径。"""
    if window.kind == "week":
        return window.stat_week_start, window.stat_week_end
    year, month = (int(x) for x in window.stat_period.split("-"))
    last_day = calendar.monthrange(year, month)[1]
    return f"{window.stat_period}-01", f"{window.stat_period}-{last_day:02d}"


def _title(kind: str, window: TimeWindow, line: str | None) -> str:
    scope = f"{line} 线" if line else "两线合计"
    start, end = _bounds(window)
    if kind == "week":
        return f"生产运营周报（{scope}）{start} ~ {end}（{window.week_label}）"
    return f"生产运营月报（{scope}）{start} ~ {end}"


def _mes_note(line: str | None) -> str:
    scope = f"仅 {line} 线" if line else "两条产线合计"
    return (
        f"{scope}；四项数量只取审核通过（approved）的日报，"
        "已提交待审（submitted）与草稿（draft）不纳入实绩；"
        "比率用周期合计值相除，分母为零显示「不适用」"
    )


# --------------------------------------------------------------------------
# 取值与标注
# --------------------------------------------------------------------------


def _pick(by_id: dict[str, MetricValue], ids: list[str]) -> list[MetricValue]:
    """按展示顺序取值；缺失的指标补一条 no_data，而不是静默省略。

    省略会让读者以为「这项没有」，而 no_data 明确表达「有这项但没取到」。
    """
    return [
        by_id[mid]
        if mid in by_id
        else MetricValue(
            metric_id=mid,
            name=mid,
            value=None,
            status="no_data",
            note="指标未返回",
        )
        for mid in ids
    ]


def _is_partial(by_id: dict[str, MetricValue], warnings: list[str]) -> bool:
    """已通过 < 应报 → 部分数据。

    题面要求「应报项尚未全部通过审核时，报表标为部分数据」，
    所以判定用应报数（日历）而不是「未报数」：
    未过审同样意味着本期的数据还不完整。
    """
    approved = _value_of(by_id, "approved_reports")
    required = _value_of(by_id, "required_days")
    if approved is None or required is None:
        return False
    if approved < required:
        gap = int(required - approved)
        missing = _value_of(by_id, "missing_reports") or 0
        unapproved = _value_of(by_id, "unapproved_reports") or 0
        warnings.append(
            f"部分数据：已通过 {int(approved)} / 应报 {int(required)}，"
            f"缺 {gap} 条（未报 {int(missing)}，未通过审核 {int(unapproved)}）。"
            "实绩按已通过日报统计，不得当作完整周期数据使用"
        )
        return True
    return False


def _value_of(by_id: dict[str, MetricValue], mid: str) -> float | None:
    v = by_id.get(mid)
    return None if v is None else v.value


def _partial_flag(
    by_id: dict[str, MetricValue], evidence, partial: bool
) -> MetricValue:
    """把「部分数据」表达成一个可断言的指标。

    不放进普通指标段，而是追加在「覆盖情况」末尾：
    它不是一个取数结果，而是对整张报表可信度的标注。
    用 1/0 表达，让 `rep.value("partial_data")` 能像其它指标一样被断言。
    """
    approved = _value_of(by_id, "approved_reports")
    required = _value_of(by_id, "required_days")
    # 「数据完整」只在「确有应报项且全部过审」时才成立。
    # 应报 0 的周期（如尚未有日报的月份）不是「完整」，而是「无应报项」——
    # 把一个啥都没有的月份盖章「数据完整」会误导读者。
    if approved is None or required is None:
        note = "覆盖数据不可用"
    elif required == 0:
        note = "本期无应报项（应报日历 required=true 为 0），不涉及完整性判定"
    elif partial:
        note = f"已通过 {int(approved)} / 应报 {int(required)}，报表标注部分数据"
    else:
        note = "应报项已全部通过审核，数据完整"
    return MetricValue(
        metric_id="partial_data",
        name="部分数据",
        value=1.0 if partial else 0.0,
        unit="bool",
        status="ok",
        rule_id="KN-01.1.3",
        note=note,
        evidence=evidence,
    )


def _rate_notes(by_id: dict[str, MetricValue]) -> list[str]:
    """比率为 None 时给出「不适用」的说明。

    None 有两种成因，必须说清是哪一种，否则会被误读成「算不出来」：
      * 分母为零 → 不适用（KN-01 §1.2 指定用词）
      * 无已通过日报 → 本期还没有可算的数据
    """
    notes: list[str] = []
    for rate_id, den_id, den_name in (
        ("completion_rate", "planned_qty", "计划量"),
        ("qualified_rate", "inspected_qty", "检验量"),
    ):
        rate = by_id.get(rate_id)
        if rate is None or rate.value is not None:
            continue
        den = _value_of(by_id, den_id)
        if den in (None, 0):
            rate.note = "不适用（分母为零）"
            notes.append(f"{rate.name}：不适用（{den_name}合计为零）")
        else:
            rate.note = "无可用数据"
            notes.append(f"{rate.name}：无可用数据（无审核通过的日报）")
    return notes


# --------------------------------------------------------------------------
# 明细（供现场追问「缺哪几天」）
# --------------------------------------------------------------------------


def _detail_rows(
    ctx: ReportContext, window: TimeWindow, line: str | None, limit: int
) -> tuple[list[dict[str, Any]], list[str]]:
    """缺报与未过审明细。

    明细从**日历**出，而不是从日报出：
    缺报的日期在日报表里根本不存在，从日报查永远查不到缺报。
    """
    warnings: list[str] = []
    rows: list[dict[str, Any]] = []
    # 区间与主报表同源：周用周一~周日，月用 1 日~月末，避免两处各算一遍
    period_start, period_end = _bounds(window)
    params: dict[str, Any] = {
        "period_start": period_start,
        "period_end": period_end,
        "limit": int(limit),
    }
    line_clause = "AND c.line_id = $line_id" if line else ""
    if line:
        params["line_id"] = line

    sql_missing = f"""
        SELECT c.date,
               c.line_id,
               COALESCE(d.status, '(无日报)') AS status,
               '未报' AS tag
        FROM cal_产线日报与应报日历 AS c
        LEFT JOIN mes_产线日报与应报日历 AS d
               ON d.date = c.date AND d.line_id = c.line_id
        WHERE c.required = true
          AND c.date BETWEEN $period_start AND $period_end
          {line_clause}
          AND (d.report_id IS NULL OR d.status = 'draft')
        ORDER BY c.date, c.line_id
        LIMIT $limit
    """
    try:
        cols, data = ctx.engine.query(sql_missing, params)
        rows.extend(dict(zip(cols, r, strict=False)) for r in data)
    except Exception as exc:  # noqa: BLE001 - 明细失败不应拖垮主报表
        warnings.append(f"未报明细查询失败：{exc}")

    sql_unapproved = f"""
        SELECT d.date,
               d.line_id,
               d.report_id,
               d.status,
               d.planned_qty,
               '未通过审核' AS tag
        FROM mes_产线日报与应报日历 AS d
        WHERE d.status IN ('submitted', 'returned')
          AND d.date BETWEEN $period_start AND $period_end
          {line_clause.replace('c.line_id', 'd.line_id')}
        ORDER BY d.date, d.line_id
        LIMIT $limit
    """
    try:
        cols, data = ctx.engine.query(sql_unapproved, params)
        rows.extend(dict(zip(cols, r, strict=False)) for r in data)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"未通过审核明细查询失败：{exc}")

    return rows, warnings
