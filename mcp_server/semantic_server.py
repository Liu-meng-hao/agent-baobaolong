"""MCP 服务端：把语义层能力暴露为标准 MCP 工具。

为什么值得做
------------
题面第 1 条允许「接模拟接口」。MCP 服务端就是那个「模拟接口」：
报表、追问、页面、外部 Agent 都通过同一套工具边界取数，
换数据源只需换一个 server，调用方不动。

一个刻意的边界：**服务端不暴露任何写入工具。**
写入必须走进程内的 HITL 闭环（草稿 → 人确认 → 幂等写入），
不适合做成「任何连上来的客户端都能调」的网络接口。

角色怎么定
----------
服务端**启动时**指定角色（`--role`），工具参数里不接受 role。
如果让调用方自己声明角色，等于把权限交给调用方——那是假权限。
生产环境应当是「一个服务端实例 = 一个已认证主体」，或用请求头做认证。

启动
----
    agentctl mcp --transport stdio
    agentctl mcp --transport http --port 9100
"""

from __future__ import annotations

import json

from mcp.server.fastmcp import FastMCP

from core.config import get_settings
from core.logging import get_logger
from services.session import describe_session, open_session

log = get_logger("mcp.server")


def build_server(role_id: str = "manager", actor: str | None = None) -> FastMCP:
    """构造 MCP 服务端（不启动传输）。"""
    settings = get_settings()
    session = open_session(role_id=role_id, actor=actor, settings=settings)
    ctx = session.ctx
    policy = session.policy

    mcp = FastMCP(
        "agent-base-semantic",
        instructions=(
            "企业经营数据语义层。取数一律用 query_metrics 或三张报表工具；"
            "任何数字都必须来自工具返回，不得自行推算。"
            f"当前服务端身份：{policy.role_id}（{policy.label}）。"
        ),
    )

    def _guard(scope: str) -> str | None:
        if not policy.can(scope):
            return f"越权：当前服务端身份 {policy.role_id} 无权访问 {scope}"
        return None

    def _provides(scope: str) -> bool:
        """本领域包是否提供这类能力。

        判据是「包里有没有任何角色被声明过该 scope」，而不是当前角色有没有：
        当前角色没有是**越权**（工具应存在并拒绝），包里谁都没有则是**本包没这能力**
        （工具不该出现）。混为一谈会让 wx 包下的 ops_daily_report 返回「越权」，
        把「万新没有运营日报」说成「你没权限看」——与 pack.yaml 的注释同一条教训。
        """
        return any(scope in r.scopes for r in getattr(ctx.pack, "roles", []))

    registered: list[str] = []

    def _register(fn, scope: str) -> None:
        """按包能力注册工具：包里没有任何角色被声明过该 scope，就不暴露它。"""
        if _provides(scope):
            mcp.tool()(fn)
            registered.append(fn.__name__)

    @mcp.tool()
    def list_metrics() -> str:
        """列出当前身份可用的指标（id、中文名、单位、权限域）。"""
        items = [m.to_dict() for m in ctx.registry.all() if policy.can(m.scope)]
        return json.dumps(items, ensure_ascii=False)

    @mcp.tool()
    def describe_metric(metric_id: str) -> str:
        """查某个指标的口径原文（怎么算、依据哪条规则）。"""
        if metric_id not in ctx.registry:
            return json.dumps(
                {"error": f"未定义指标：{metric_id}", "available": [m.id for m in ctx.registry.all()]},
                ensure_ascii=False,
            )
        m = ctx.registry.get(metric_id)
        return json.dumps(
            {
                "id": m.id,
                "name": m.name,
                "unit": m.unit,
                "entity": m.entity,
                "window": m.window,
                "rule_id": m.rule_id,
                "rule_doc": m.rule_doc,
                "scope": m.scope,
            },
            ensure_ascii=False,
        )

    @mcp.tool()
    def query_metrics(
        metrics: list[str],
        date: str | None = None,
        period: str | None = None,
        dimensions: list[str] | None = None,
        filters: dict[str, str] | None = None,
    ) -> str:
        """按指标取数。取任何数字的唯一入口。

        返回里带 evidence（业务时点、数据版本、数据截至），回答时应一并说明。
        指标不存在、维度不匹配、越权都会返回 error。
        """
        from semantic.query import QuerySpec, TimeWindow

        spec = QuerySpec(
            metrics=metrics,
            window=TimeWindow(
                kind="period" if period else "day",
                as_of=ctx.as_of,
                date=date,
                period=period,
            ),
            dimensions=dimensions or [],
            filters=filters or {},
        )
        try:
            values, table, evidence = ctx.compiler.run(spec, ctx.engine, policy=policy)
        except Exception as exc:  # noqa: BLE001
            return json.dumps(
                {"error": str(exc), "kind": type(exc).__name__}, ensure_ascii=False
            )
        return json.dumps(
            {
                "values": [v.model_dump() for v in values],
                "table": table[:50],
                "evidence": evidence.model_dump(),
            },
            ensure_ascii=False,
        )

    def ops_daily_report(date: str | None = None, detail_limit: int = 0) -> str:
        """企业运营日报：计划发货 / 已发货 / 当完工过检 / 当前可发货 / 待核实。"""
        from reports.ops_daily import build_ops_daily

        err = _guard("ops.read")
        if err:
            return json.dumps({"error": err}, ensure_ascii=False)
        rep = build_ops_daily(ctx, stat_date=date, detail_limit=detail_limit)
        return json.dumps(rep.to_dict(), ensure_ascii=False)

    _register(ops_daily_report, "ops.read")

    def approval_daily_report(date: str | None = None, detail_limit: int = 0) -> str:
        """企业审批监控日报：当日新增/完成、待审批、即将超时、已超时、时限待核实。"""
        from reports.approval_daily import build_approval_daily

        err = _guard("approval.read")
        if err:
            return json.dumps({"error": err}, ensure_ascii=False)
        rep = build_approval_daily(ctx, stat_date=date, detail_limit=detail_limit)
        return json.dumps(rep.to_dict(), ensure_ascii=False)

    _register(approval_daily_report, "approval.read")

    def profit_monthly_report(period: str | None = None) -> str:
        """企业利润月报：最近已结账月的营收/成本/费用/利润，含科目级变动归因。

        未结账月份会被拒绝——这是口径要求，不是故障。
        """
        from reports.profit_monthly import build_profit_monthly

        err = _guard("profit.read")
        if err:
            return json.dumps({"error": err}, ensure_ascii=False)
        try:
            rep = build_profit_monthly(ctx, period=period)
        except ValueError as exc:
            return json.dumps({"error": str(exc), "kind": "unclosed_period"}, ensure_ascii=False)
        return json.dumps(rep.to_dict(), ensure_ascii=False)

    _register(profit_monthly_report, "profit.read")

    def period_report(
        kind: str,
        period_value: str,
        line: str | None = None,
        detail_limit: int = 0,
    ) -> str:
        """周期报表（周报 / 月报）：MES 实绩 + ERP 到期工单 + 覆盖情况。

        kind = "week"  周报，period_value 为周内任意一天 YYYY-MM-DD（自动归到该周周一）
             = "month" 月报，period_value 为 YYYY-MM
        line 缺省为两线合计，"A"/"B" 为单线。
        主管看实时数；管理者读正式版（未发布则明确提示「待主管发布」，不回落实时数）。
        报表数字一律来自本工具返回，不得自行推算。
        """
        from services.publish import NotPublished, Publisher

        err = _guard("report.read")
        if err:
            return json.dumps({"error": err}, ensure_ascii=False)
        try:
            rep = Publisher(ctx).view(
                kind=kind, period_value=period_value, line=line, detail_limit=detail_limit
            )
        except NotPublished as exc:
            return json.dumps({"error": str(exc), "kind": "not_published"}, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001 - 指标未定义/越权/窗口错配都返回可读 error
            return json.dumps(
                {"error": str(exc), "kind": type(exc).__name__}, ensure_ascii=False
            )
        return json.dumps(rep.to_dict(), ensure_ascii=False)

    _register(period_report, "report.read")

    @mcp.tool()
    def session_info() -> str:
        """当前服务端的身份、业务时点与数据版本（用于核对口径）。"""
        return json.dumps(describe_session(session), ensure_ascii=False)

    # 4 个通用工具（指标目录 / 描述 / 取数 / 会话），其余按包能力裁剪
    log.info("mcp.server.built", role=policy.role_id, tools=4 + len(registered))
    return mcp


def run(transport: str = "stdio", role_id: str = "manager", port: int = 9100) -> None:
    server = build_server(role_id=role_id)
    if transport == "http":
        server.settings.port = port
        server.run(transport="streamable-http")
    elif transport == "sse":
        server.settings.port = port
        server.run(transport="sse")
    else:
        server.run(transport="stdio")