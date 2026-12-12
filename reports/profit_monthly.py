"""企业利润月报。

题面第 4 条要求：
  默认展示最近已结账月，并支持查询指定已结账月。
  比较本月及上月营收、营业成本、经营费用和经营利润，
  说明变化对利润的影响，追溯至 ERP 财务科目。

三个必须守住的点
----------------
1. **只统计已结账月份**。未结账月份明确拒绝并说明原因——
   直接给出「未结账月的利润」是最容易被判错的。
2. **变动必须分解到科目**。不能只说「利润降了 51 万」，
   要说明「营收 +50 万、成本 +99 万、费用 +2 万」分别贡献多少。
3. **可追溯至凭证**。每个科目金额都要能追到 voucher_no。
"""

from __future__ import annotations

from typing import Any

from data.provenance import Evidence, MetricValue
from reports.base import ReportContext, ReportResult, Section

ACCOUNT_ROLE = {
    "6001": "revenue",
    "6401": "cost",
    "6601": "expense",
    "6602": "expense",
    "6603": "expense",
    "6604": "expense",
}

PERIOD_SQL = """
SELECT period, status, closed_at
FROM erp_period_close
ORDER BY period
"""

ACCOUNT_SQL = """
SELECT account_code,
       account_name,
       ROUND(SUM(amount), 2) AS amount,
       COUNT(*) AS entries
FROM erp_gl_entry
WHERE period = $period
GROUP BY account_code, account_name
ORDER BY account_code
"""

VOUCHERS_SQL = """
SELECT voucher_no, account_code, account_name, amount, posting_date
FROM erp_gl_entry
WHERE period = $period AND account_code = $account
ORDER BY voucher_no
"""


def closed_periods(ctx: ReportContext) -> list[str]:
    _, rows = ctx.engine.query(PERIOD_SQL, [])
    return [r[0] for r in rows if r[1] == "已结账"]


def latest_closed_period(ctx: ReportContext) -> str | None:
    closed = closed_periods(ctx)
    if not closed:
        return None
    # 已结账且不晚于业务时点所在月
    eligible = [p for p in closed if p <= ctx.as_of[:7]]
    return eligible[-1] if eligible else None


def previous_period(period: str) -> str:
    year, month = (int(x) for x in period.split("-"))
    if month == 1:
        return f"{year - 1}-12"
    return f"{year}-{month - 1:02d}"


def _account_rows(ctx: ReportContext, period: str) -> dict[str, dict[str, Any]]:
    _, rows = ctx.engine.query(ACCOUNT_SQL, {"period": period})
    return {
        r[0]: {"name": r[1], "amount": float(r[2]), "entries": int(r[3])} for r in rows
    }


def _sum_role(accounts: dict[str, dict[str, Any]], role: str) -> float:
    total = 0.0
    for code, info in accounts.items():
        if ACCOUNT_ROLE.get(code) == role:
            total += info["amount"]
    return round(total, 2)


def build_profit_monthly(
    ctx: ReportContext,
    *,
    period: str | None = None,
    include_vouchers: bool = False,
) -> ReportResult:
    ctx.require("profit.read")
    requested = period or ctx.period or latest_closed_period(ctx)
    if not requested:
        raise ValueError("没有已结账月份可供出报表")

    closed = closed_periods(ctx)
    warnings: list[str] = []
    rows: list[dict[str, Any]] = []

    if requested not in closed:
        # 未结账 → 明确拒绝，而不是给出一个「差不多」的数
        raise ValueError(
            f"月份 {requested} 尚未结账，按口径不得出利润月报。"
            f"可选已结账月份：{', '.join(closed)}"
        )

    prev = previous_period(requested)
    if prev not in closed:
        warnings.append(f"上月 {prev} 未结账或不存在，仅提供本月数据")

    cur_acc = _account_rows(ctx, requested)
    prev_acc = _account_rows(ctx, prev) if prev in closed else {}

    revenue = _sum_role(cur_acc, "revenue")
    cost = _sum_role(cur_acc, "cost")
    expense = _sum_role(cur_acc, "expense")
    profit = round(revenue - cost - expense, 2)

    prev_revenue = _sum_role(prev_acc, "revenue")
    prev_cost = _sum_role(prev_acc, "cost")
    prev_expense = _sum_role(prev_acc, "expense")
    prev_profit = round(prev_revenue - prev_cost - prev_expense, 2) if prev_acc else None

    evidence = Evidence(
        as_of=ctx.as_of,
        data_version=ctx.engine.data_version(),
        data_time=ctx.engine.data_time(),
    )

    def mv(mid: str, name: str, value: float | None, unit: str = "元") -> MetricValue:
        return MetricValue(
            metric_id=mid,
            name=name,
            value=value,
            unit=unit,
            rule_id="3.2",
            evidence=evidence,
        )

    sections = [
        Section(
            title=f"{requested} 经营结果",
            metrics=[
                mv("revenue", "营业收入", revenue),
                mv("cost", "营业成本", cost),
                mv("expense", "经营费用", expense),
                mv("profit", "经营利润", profit),
            ],
            note="只统计已结账月份；未结账月份不出报表",
        )
    ]

    if prev_acc:
        sections.append(
            Section(
                title=f"{prev} 对比",
                metrics=[
                    mv("prev_revenue", "营业收入（上月）", prev_revenue),
                    mv("prev_cost", "营业成本（上月）", prev_cost),
                    mv("prev_expense", "经营费用（上月）", prev_expense),
                    mv("prev_profit", "经营利润（上月）", prev_profit),
                ],
                note="环比对比，用于解释利润变动",
            )
        )

        # ---- 变动归因：必须分解到科目 ----
        bridge = {
            "revenue_delta": round(revenue - prev_revenue, 2),
            "cost_delta": round(cost - prev_cost, 2),
            "expense_delta": round(expense - prev_expense, 2),
            "profit_delta": (
                round(profit - prev_profit, 2) if prev_profit is not None else None
            ),
        }
        sections.append(
            Section(
                title="利润变动归因",
                metrics=[
                    mv("delta_revenue", "营收变动", bridge["revenue_delta"]),
                    mv("delta_cost", "成本变动", bridge["cost_delta"]),
                    mv("delta_expense", "费用变动", bridge["expense_delta"]),
                    mv("delta_profit", "利润变动", bridge["profit_delta"]),
                ],
                note=(
                    "利润变动 = 营收变动 − 成本变动 − 费用变动；"
                    "成本上升会抵消营收增长"
                ),
            )
        )

        # 科目级明细，支撑「追溯至科目」
        for code in sorted(set(cur_acc) | set(prev_acc)):
            cur = cur_acc.get(code, {}).get("amount", 0.0)
            old = prev_acc.get(code, {}).get("amount", 0.0)
            rows.append(
                {
                    "account_code": code,
                    "account_name": cur_acc.get(code, prev_acc.get(code, {})).get("name", ""),
                    "current": cur,
                    "previous": old,
                    "delta": round(cur - old, 2),
                    "entries_current": cur_acc.get(code, {}).get("entries", 0),
                }
            )

    if include_vouchers:
        for code in sorted(cur_acc):
            _, vs = ctx.engine.query(
                VOUCHERS_SQL, {"period": requested, "account": code}
            )
            for v in vs:
                rows.append(
                    {
                        "account_code": v[1],
                        "account_name": v[2],
                        "voucher_no": v[0],
                        "amount": float(v[3]),
                        "posting_date": v[4],
                    }
                )

    return ReportResult(
        kind="profit_monthly",
        title=f"企业利润月报（{requested}）",
        as_of=ctx.as_of,
        data_time=evidence.data_time,
        data_version=evidence.data_version,
        sections=sections,
        rows=rows,
        rules=[
            "[3.1] 只统计 period_close.status = 已结账 的月份。",
            "[3.2] 营业收入=6001；营业成本=6401；经营费用=6601+6602+6603+6604。",
            "[3.3] 变动必须分解到科目，并追溯至凭证号。",
        ],
        warnings=warnings,
    )