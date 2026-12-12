"""工具层：把语义层能力暴露给智能体。

设计原则
--------
1. **工具只做「决策 → 取数」的翻译**，不自己写 SQL；
2. **每个工具都带权限**：越权时抛 PermissionDenied，由上层拒答并留痕；
3. **参数用 Pydantic 约束**，模型不可能传出自由 SQL；
4. **返回值是结构化数据**（含 provenance），不是自然语言。

这一层是「模型碰不到数据库」的具体实现：模型能做的只有
「选哪个指标、哪个统计日、哪个维度」，剩下的全在代码里。
"""

from __future__ import annotations

from typing import Any

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from reports.approval_daily import build_approval_daily
from reports.base import ReportContext
from reports.ops_daily import build_ops_daily
from reports.profit_monthly import build_profit_monthly, closed_periods
from semantic.policy import PermissionDenied, RoleContext
from semantic.query import QuerySpec, TimeWindow

# ============ 参数契约 ============


class QueryMetricsArgs(BaseModel):
    metrics: list[str] = Field(description="指标 id 列表，如 planned_ship_orders")
    date: str | None = Field(default=None, description="统计日 YYYY-MM-DD，留空为当天")
    period: str | None = Field(default=None, description="月份 YYYY-MM，仅月报类指标用")
    dimensions: list[str] = Field(default_factory=list, description="分组维度，如 customer_code")
    filters: dict[str, str] = Field(default_factory=dict, description="受限过滤，键须在白名单")
    detail: bool = Field(default=False, description="是否要明细行")


class ReportArgs(BaseModel):
    date: str | None = Field(default=None, description="统计日 YYYY-MM-DD")
    period: str | None = Field(default=None, description="月份 YYYY-MM，仅利润月报用")
    detail_limit: int = Field(default=0, ge=0, le=200, description="明细行数上限")


class OpsReportArgs(BaseModel):
    """运营日报参数：不要 period——多一个无关字段就会传进函数而报错。"""

    date: str | None = Field(default=None, description="统计日 YYYY-MM-DD，留空为业务时点当天")
    detail_limit: int = Field(default=0, ge=0, le=200, description="明细行数上限")


class ApprovalReportArgs(BaseModel):
    date: str | None = Field(default=None, description="统计日 YYYY-MM-DD")
    detail_limit: int = Field(default=0, ge=0, le=200, description="明细行数上限")


class ProfitReportArgs(BaseModel):
    period: str | None = Field(default=None, description="月份 YYYY-MM，留空取最近已结账月")


class MetricArgs(BaseModel):
    metric_id: str = Field(description="指标 id")


class EmptyArgs(BaseModel):
    pass


class PeriodReportArgs(BaseModel):
    """生产运营周期报表参数。"""

    kind: str = Field(
        default="week",
        description="week（自然周，周一~周日）或 month（自然月）",
    )
    period_value: str | None = Field(
        default=None,
        description="周：周内任意一天 YYYY-MM-DD；月：YYYY-MM。留空取业务时点所在周/月",
    )
    line: str | None = Field(
        default=None, description="产线 A 或 B；留空表示两线合计"
    )
    detail_limit: int = Field(
        default=0, description="附缺报与未通过审核明细的行数上限，0 表示不要明细"
    )


# 工具 → 所需权限域。None 表示「人人可用，但内容按角色裁剪」。
TOOL_SCOPES: dict[str, str | None] = {
    "list_metrics": None,
    "describe_metric": None,
    "query_metrics": None,          # 具体指标在编译期逐个校验
    "list_my_todos": "todo.read.self",
    "oa_draft_todo": "oa.write",
    "oa_get_todo": None,
    "oa_list_written_todos": None,
    "daily_draft_report": "daily.write",
    "daily_get_report": None,
    "daily_list_reports": None,
    "policy_search": "policy.read",
    "policy_get": "policy.read",
    "policy_list": "policy.read",
    # 万新电气：生产运营周报/月报（题面要求 3、5、6）
    "report_period": "report.read",
    "report_ops_daily": "ops.read",
    "report_approval_daily": "approval.read",
    "report_profit_monthly": "profit.read",
    "list_closed_periods": "profit.read",
}


def _allowed(tool_name: str, policy: RoleContext) -> bool:
    scope = TOOL_SCOPES.get(tool_name)
    return scope is None or policy.can(scope)


# ============ 工具工厂 ============


def build_semantic_tools(ctx: ReportContext, policy: RoleContext) -> list[Any]:
    """按当前会话上下文与角色构造工具集。

    用闭包而不是全局单例：工具天生绑定「这一个会话的业务时点与角色」，
    这样并发会话之间不会串味。
    """
    from services.oa import OAWriter
    from tools.daily import build_daily_tools
    from tools.knowledge import build_knowledge_tools
    from tools.oa import build_oa_tools

    core_tools = _build_read_tools(ctx, policy)
    # 没有存储/时钟就没法落草稿，此时不给写入类工具（而不是给一个会崩的工具）
    if ctx.storage is not None and ctx.clock is not None:
        oa_tools = build_oa_tools(OAWriter(ctx.storage, ctx.clock, policy), policy)
        from services.daily_report import DailyReportWriter

        daily_tools = build_daily_tools(
            DailyReportWriter(ctx.storage, ctx.clock, policy, ctx.engine), policy
        )
    else:
        oa_tools = []
        daily_tools = []

    knowledge_tools = build_knowledge_tools(ctx, policy)
    all_tools = core_tools + oa_tools + daily_tools + knowledge_tools
    return [t for t in all_tools if _allowed(t.name, policy)]


def _build_read_tools(ctx: ReportContext, policy: RoleContext) -> list[Any]:
    """只读工具集。"""

    def _spec(args: QueryMetricsArgs) -> QuerySpec:
        kind = "period" if args.period else "day"
        window = TimeWindow(
            kind=kind,
            as_of=ctx.as_of,
            date=args.date,
            period=args.period,
        )
        return QuerySpec(
            metrics=args.metrics,
            window=window,
            dimensions=args.dimensions,
            filters=args.filters,
            detail=args.detail,
        )

    @tool("list_metrics", args_schema=EmptyArgs)
    def list_metrics() -> list[dict]:
        """列出**当前角色**可用的指标（id、中文名、单位、所属权限域）。

        在回答「有哪些指标」「能看什么」之类的问题时先用它。
        员工角色看不到利润类指标——这不是提示词约束，是清单本身被裁剪了。
        """
        return [
            m.to_dict() for m in ctx.registry.all() if policy.can(m.scope)
        ]

    @tool("list_my_todos", args_schema=EmptyArgs)
    def list_my_todos() -> dict:
        """列出**当前登录人名下**的待办（行级过滤到本人）。

        员工问「我有什么待办」时用它。返回只包含 owner = 当前用户 的行，
        这是数据层强制过滤，与角色无关地生效。
        """
        sql = "SELECT todo_no, title, status, due_at, dept, related_no FROM oa_todo"
        params: dict[str, Any] = {}
        if policy.row_filter:
            sql += f" WHERE ({policy.row_filter})"
            params.update(policy.row_params)
        sql += " ORDER BY due_at NULLS LAST LIMIT 50"
        try:
            cols, rows = ctx.engine.query(sql, params)
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc)}
        return {
            "items": [dict(zip(cols, r, strict=False)) for r in rows],
            "row_filter": policy.row_filter or "(未限制)",
        }

    @tool("describe_metric", args_schema=MetricArgs)
    def describe_metric(metric_id: str) -> dict:
        """查某个指标的**口径原文**：它到底怎么算、依据哪条规则。

        回答「已发货是怎么算的」「为什么这个数和我想的不一样」时用它。
        不要凭记忆解释口径，一律以这里返回的原文为准。
        """
        if metric_id not in ctx.registry:
            return {"error": f"未定义指标：{metric_id}"}
        m = ctx.registry.get(metric_id)
        return {
            "id": m.id,
            "name": m.name,
            "unit": m.unit,
            "entity": m.entity,
            "window": m.window,
            "rule_id": m.rule_id,
            "rule_doc": m.rule_doc,
            "scope": m.scope,
        }

    @tool("query_metrics", args_schema=QueryMetricsArgs)
    def query_metrics(
        metrics: list[str],
        date: str | None = None,
        period: str | None = None,
        dimensions: list[str] | None = None,
        filters: dict[str, str] | None = None,
        detail: bool = False,
    ) -> dict:
        """按指标取数。这是取任何数字的唯一入口。

        原则：
        - 数字只能来自这里，不能凭印象给；
        - 返回里带 `evidence`（数据版本、业务时点、数据截至），回答时要一并说明；
        - 指标不存在、维度不匹配、越权，都会返回 error，请据此向用户解释。
        """
        try:
            spec = _spec(
                QueryMetricsArgs(
                    metrics=metrics,
                    date=date,
                    period=period,
                    dimensions=dimensions or [],
                    filters=filters or {},
                    detail=detail,
                )
            )
            values, table, evidence = ctx.compiler.run(spec, ctx.engine, policy=policy)
        except PermissionDenied as exc:
            return {"error": f"越权：{exc}", "kind": "permission_denied"}
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc), "kind": type(exc).__name__}

        return {
            "values": [v.model_dump() for v in values],
            "table": table[:50],
            "evidence": evidence.model_dump(),
        }

    @tool("report_ops_daily", args_schema=OpsReportArgs)
    def report_ops_daily(date: str | None = None, detail_limit: int = 0) -> dict:
        """生成企业运营日报：计划发货 / 已发货 / 当完工过检 / 当前可发货 / 待核实。

        用户说「今天/昨天/某天的运营情况」「发货怎么样」时用它。
        """
        try:
            rep = build_ops_daily(ctx, stat_date=date, detail_limit=detail_limit)
        except PermissionDenied as exc:
            return {"error": f"越权：{exc}", "kind": "permission_denied"}
        return rep.to_dict()

    @tool("report_approval_daily", args_schema=ApprovalReportArgs)
    def report_approval_daily(date: str | None = None, detail_limit: int = 0) -> dict:
        """生成企业审批监控日报：当日新增/完成、待审批、即将超时、已超时、时限待核实。

        用户问「审批积压」「哪些要超时」时用它。
        """
        try:
            rep = build_approval_daily(ctx, stat_date=date, detail_limit=detail_limit)
        except PermissionDenied as exc:
            return {"error": f"越权：{exc}", "kind": "permission_denied"}
        return rep.to_dict()

    @tool("report_profit_monthly", args_schema=ProfitReportArgs)
    def report_profit_monthly(period: str | None = None) -> dict:
        """生成企业利润月报：最近已结账月的营收/成本/费用/利润，含科目级变动归因。

        用户问「上个月赚了多少」「利润为什么掉了」时用它。
        未结账月份会被拒绝——这是口径要求，不是故障。
        """
        try:
            rep = build_profit_monthly(ctx, period=period)
        except PermissionDenied as exc:
            return {"error": f"越权：{exc}", "kind": "permission_denied"}
        except ValueError as exc:
            return {"error": str(exc), "kind": "unclosed_period"}
        return rep.to_dict()

    @tool("list_closed_periods", args_schema=EmptyArgs)
    def list_closed_periods() -> dict:
        """列出已结账月份。用户问「哪几个月能出利润表」时用它。"""
        return {"closed_periods": closed_periods(ctx)}

    @tool("report_period", args_schema=PeriodReportArgs)
    def report_period(
        kind: str = "week",
        period_value: str | None = None,
        line: str | None = None,
        detail_limit: int = 0,
    ) -> dict:
        """生成生产运营周报或月报（MES 实绩 / ERP 到期工单 / 覆盖情况三段）。

        用户问「出个周报」「11 月月报怎么样」「A 线本周产量」时用它。
        - kind="week"：自然周，周一至周日，跨月取整周；
        - kind="month"：自然月。
        - line 留空为两线合计，填 A / B 为单线。
        报表按身份分流：主管（report.write）看实时数并据此签发；
        管理人员只有 report.read，读到的是**已签发的正式版**，
        没有正式版时返回 not_published，要如实告诉用户「待主管签发」。
        四项数量只统计审核通过的日报；缺报与未通过审核单列在覆盖情况里。
        """
        from services.publish import NotPublished, Publisher

        if kind not in ("week", "month"):
            return {"error": f"kind 只能是 week 或 month，收到 {kind!r}", "kind": "invalid"}
        if ctx.storage is None or ctx.clock is None:
            return {"error": "当前会话没有存储，无法出周期报表", "kind": "unavailable"}

        value = period_value or (ctx.stat_date if kind == "week" else (ctx.as_of or "")[:7])
        try:
            rep = Publisher(ctx).view(
                kind=kind,
                period_value=value,
                line=line or None,
                detail_limit=max(0, min(int(detail_limit or 0), 50)),
            )
        except PermissionDenied as exc:
            return {"error": f"越权：{exc}", "kind": "permission_denied"}
        except NotPublished as exc:
            return {"error": str(exc), "kind": "not_published"}
        except ValueError as exc:
            return {"error": str(exc), "kind": "invalid"}
        return rep.to_dict()

    return [
        list_metrics,
        describe_metric,
        query_metrics,
        list_my_todos,
        report_period,
        report_ops_daily,
        report_approval_daily,
        report_profit_monthly,
        list_closed_periods,
    ]


def tool_names(tools: list[Any]) -> list[str]:
    return [t.name for t in tools]