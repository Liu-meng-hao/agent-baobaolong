"""企业运营日报。

题面第 2 条要求：
  按统计日显示「计划发货、已发货、已完工且通过质检、当前可发货、待核实的订单」，
  按《交付与审批办理说明》的口径核对 ERP 出库状态和 MES 工单，汇总可追溯至源单。

结构设计
--------
五个数分三组，因为它们的**时间语义不同**，混在一起会算错：
  * 计划发货 / 已发货 → 按统计日（窗口=day）
  * 已完工且通过质检   → 按统计日 + 累计两个口径都要给（题面有歧义，两个都给最稳）
  * 当前可发货 / 待核实 → 累计（窗口=none，表「此刻为止」）

这样也顺带解决了「按统计日」与「此刻状态」的张力：
可以发货是**状态**，不是某天发生的事。
"""

from __future__ import annotations

from reports.base import ReportContext, ReportResult, Section, collect_rules
from semantic.query import QuerySpec, TimeWindow

OPS_DAY_METRICS = [
    "planned_ship_orders",
    "planned_ship_qty",
    "shipped_orders",
    "shipped_qty",
    "finished_passed_on_day",
]

OPS_STATE_METRICS = [
    "ready_to_ship_orders",
    "pending_verify_orders",
]

OPS_CUMULATIVE_METRICS = ["finished_passed_orders", "finished_passed_qty"]


def build_ops_daily(
    ctx: ReportContext,
    *,
    stat_date: str | None = None,
    detail_limit: int = 50,
) -> ReportResult:
    ctx.require("ops.read")
    stat = stat_date or ctx.stat_date or ctx.as_of[:10]

    # ---- 1. 按统计日 ----
    day_spec = QuerySpec(
        metrics=OPS_DAY_METRICS,
        window=TimeWindow(kind="day", as_of=ctx.as_of, date=stat),
    )
    day_values, _, evidence = ctx.compiler.run(day_spec, ctx.engine)

    # ---- 2. 此刻状态（累计）----
    state_spec = QuerySpec(
        metrics=OPS_STATE_METRICS + OPS_CUMULATIVE_METRICS,
        window=TimeWindow(kind="all", as_of=ctx.as_of),
    )
    state_values, _, _ = ctx.compiler.run(state_spec, ctx.engine)

    sections = [
        Section(
            title=f"{stat} 当日",
            metrics=day_values,
            note="按统计日归集；计划发货取承诺发货日，已发货取 ERP 出库日",
        ),
        Section(
            title="此刻状态",
            metrics=state_values,
            note="累计口径，截至业务时点；「当前可发货」是状态而非当日事件",
        ),
    ]

    # ---- 3. 明细 ----
    rows: list[dict] = []
    warnings: list[str] = []

    # 警示从「指标值」推导，而不是从「明细查询是否执行」推导：
    # 关掉明细（detail_limit=0）时，该报的问题仍然要报出来。
    pending = next(
        (v.value for v in state_values if v.metric_id == "pending_verify_orders"), None
    )
    if pending:
        warnings.append(
            f"存在 {int(pending)} 条「ERP 已出库但 MES 未完工/无工单」的记录，"
            f"已标待核实，未自动裁决"
        )

    if detail_limit > 0:
        detail, detail_warn = _detail_rows(ctx, stat, detail_limit)
        rows = detail
        warnings.extend(w for w in detail_warn if w not in warnings)

    result = ReportResult(
        kind="ops_daily",
        title=f"企业运营日报（{stat}）",
        as_of=ctx.as_of,
        data_time=evidence.data_time,
        data_version=evidence.data_version,
        sections=sections,
        rows=rows,
        rules=collect_rules(
            ctx, OPS_DAY_METRICS + OPS_STATE_METRICS + OPS_CUMULATIVE_METRICS
        ),
        warnings=warnings,
    )
    return result


def _detail_rows(ctx: ReportContext, stat: str, limit: int = 30) -> tuple[list[dict], list[str]]:
    """明细清单：可发货、待核实、当日计划未发。

    每行都带源单号与判断依据，支撑「汇总可追溯至源单」。
    """
    warnings: list[str] = []
    rows: list[dict] = []

    # 可发货：工单已完工 + 有合格质检 + 尚未出库
    sql_ready = """
        SELECT wo.order_no,
               wo.wo_no,
               wo.material_code,
               wo.qty,
               wo.workshop,
               ins.insp_no,
               '可发货' AS tag
        FROM mes_work_order AS wo
        JOIN mes_inspection AS ins ON ins.wo_no = wo.wo_no AND ins.result = '合格'
        WHERE wo.status = '已完工'
          AND NOT EXISTS (
            SELECT 1 FROM erp_shipment AS shipment
            WHERE shipment.order_no = wo.order_no AND shipment.status = '已出库'
          )
        ORDER BY wo.order_no
        LIMIT 30
    """
    try:
        cols, data = ctx.engine.query(sql_ready, [])
        rows.extend(dict(zip(cols, r, strict=False)) for r in data)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"可发货明细查询失败：{exc}")

    # 待核实：已出库但工单未完工或无工单
    sql_pending = """
        SELECT shipment.order_no,
               shipment.shipment_no,
               shipment.qty,
               shipment.ship_date,
               COALESCE(wo.wo_no, '(无工单)') AS wo_no,
               COALESCE(wo.status, '(无工单)') AS wo_status,
               '待核实' AS tag
        FROM erp_shipment AS shipment
        LEFT JOIN mes_work_order AS wo ON wo.order_no = shipment.order_no
        WHERE shipment.status = '已出库'
          AND (wo.order_no IS NULL OR wo.status <> '已完工')
        ORDER BY shipment.order_no
        LIMIT 30
    """
    try:
        cols, data = ctx.engine.query(sql_pending, [])
        rows.extend(dict(zip(cols, r, strict=False)) for r in data)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"待核实明细查询失败：{exc}")

    # 当日计划未发
    sql_late = """
        SELECT ord.order_no,
               ord.customer_name,
               ord.material_code,
               ord.qty,
               ord.planned_ship_date,
               ord.status,
               '计划未发' AS tag
        FROM erp_order AS ord
        WHERE CAST(ord.planned_ship_date AS DATE) = CAST(? AS DATE)
          AND ord.status = '未发货'
        ORDER BY ord.order_no
        LIMIT 20
    """
    try:
        cols, data = ctx.engine.query(sql_late, [stat])
        rows.extend(dict(zip(cols, r, strict=False)) for r in data)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"计划未发明细查询失败：{exc}")

    return rows, warnings