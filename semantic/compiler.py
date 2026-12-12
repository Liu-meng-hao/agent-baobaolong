"""指标编译器：QuerySpec → 按实体分组的 SQL + 参数 + 溯源。

这是整个底座最关键的一段代码。

一条重要教训（实测得来）
------------------------
第一版把所有指标塞进一条 SQL，结果数值全错：
`planned_ship_qty` 在订单表、`shipped_qty` 在出库表、`finished_passed` 在工单表，
三者**粒度不同**。塞进同一条 FROM 会产生叉乘，而 WHERE 里的时间条件
会互相过滤掉对方需要的行。

结论：**指标必须按（实体, 窗口）分组，逐条编译、逐条执行、最后合并。**
这不是性能取舍，是正确的必要条件。

注入为什��必须在这里
--------------------
如果让每个报表自己写 `WHERE planned_ship_date = 今天`，就一定会有人写漏、
或者用 `now()`。放在编译期，"时间语义"与"越界防护"就只实现一次。

命名参数
--------
DuckDB 支持 `$name`，可重复引用，可用于 WHERE；
但**不支持与 `?` 混用**。因此全部使用命名参数，绝不拼接用户可控值。
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from typing import Any

from data.engine import DataEngine
from data.provenance import Evidence, MetricValue, SourceRef
from semantic.policy import PermissionDenied, RoleContext
from semantic.query import QuerySpec, validate_spec
from semantic.registry import MetricDef, MetricRegistry


class CompileError(Exception):
    pass


class ExecutionError(Exception):
    pass


# 视图 → 公式里使用的别名。
# 必须显式映射，不能从视图名推导：
#   `erp_order` 推导出的 `order` 是 SQL 保留字；
#   而 `mes_work_order` 推导出的 `work_order` 也不便书写。
# 公式与 FROM 子句必须共用这一张表，否则会静默拼出错误 SQL。
VIEW_ALIAS = {
    "erp_order": "ord",
    "erp_shipment": "shipment",
    "erp_gl_entry": "gl",
    "erp_period_close": "pc",
    "mes_work_order": "wo",
    "mes_operation": "op",
    "mes_inspection": "ins",
    "oa_approval": "approval",
    "oa_todo": "todo",
    # 万新电气领域包（packs/wx）
    "mes_产线日报与应报日历": "daily",
    "cal_产线日报与应报日历": "cal",
    "erp_ERP工单计划": "orders",
    "oa_OA流程配置": "routes",
}


def alias_of(view: str) -> str:
    return VIEW_ALIAS.get(view, view.split("_", 1)[-1])


# 维度 → (表达式, 所属视图)
DIMENSIONS: dict[str, tuple[str, str]] = {
    "status": ("status", ""),  # 由实体决定
    "customer_code": ("customer_code", "erp_order"),
    "customer_name": ("customer_name", "erp_order"),
    "material_code": ("material_code", "erp_order"),
    "workshop": ("workshop", "mes_work_order"),
    "account_code": ("account_code", "erp_gl_entry"),
    "account_name": ("account_name", "erp_gl_entry"),
    "period": ("period", "erp_gl_entry"),
    "type": ("type", "oa_approval"),
    "node": ("node", "oa_approval"),
    "approver": ("approver", "oa_approval"),
    "submitter": ("submitter", "oa_approval"),
    "owner": ("owner", "oa_todo"),
    "dept": ("dept", "oa_todo"),
    "order_date": ("CAST(order_date AS DATE)", "erp_order"),
    "planned_ship_date": ("CAST(planned_ship_date AS DATE)", "erp_order"),
    "ship_date": ("CAST(ship_date AS DATE)", "erp_shipment"),
    "submitted_at": ("CAST(submitted_at AS DATE)", "oa_approval"),
    "wo_date": ("CAST(planned_start AS DATE)", "mes_work_order"),
    # 万新电气领域包
    "line_id": ("line_id", ""),  # 由实体决定（日报与日历都有）
    "daily_date": ("CAST(date AS DATE)", "mes_产线日报与应报日历"),
    "cal_date": ("CAST(date AS DATE)", "cal_产线日报与应报日历"),
    "due_date": ("CAST(due_date AS DATE)", "erp_ERP工单计划"),
    "report_status": ("status", "mes_产线日报与应报日历"),
}


@dataclass
class CompiledQuery:
    """一条针对某个实体的查询。"""

    entity: str
    sql: str
    params: dict[str, Any]
    metrics: list[MetricDef]
    dimensions: list[str] = field(default_factory=list)


@dataclass
class CompiledBundle:
    """一次 QuerySpec 编译出的全部查询。"""

    queries: list[CompiledQuery]
    warnings: list[str] = field(default_factory=list)

    @property
    def sql(self) -> str:
        """便于调试：把各条 SQL 拼起来看。"""
        return "\n\n-- ".join(f"[{q.entity}]\n{q.sql}" for q in self.queries)


class Compiler:
    def __init__(self, registry: MetricRegistry, pack) -> None:
        self.registry = registry
        self.pack = pack

    # ============ 编译 ============

    def compile(self, spec: QuerySpec, policy: RoleContext | None = None) -> CompiledBundle:
        errors = validate_spec(spec, self.registry)
        if errors:
            raise CompileError("；".join(errors))

        warnings: list[str] = []

        # 权限：在编译期就否决，而不是等到取数之后
        if policy is not None:
            for mid in spec.metrics:
                metric = self.registry.get(mid)
                policy.require(metric.scope)

        # 基础参数（命名参数，全部由系统提供）
        base: dict[str, Any] = {"biz_now": spec.window.as_of}
        # biz_date 一律给：即使窗口是 all，指标公式里仍可能引用它
        base["biz_date"] = spec.window.stat_date
        if spec.window.kind in {"month", "period"}:
            base["period"] = spec.window.stat_period
        if spec.window.kind == "week":
            # 周窗口把区间显式注入，指标公式用 BETWEEN $week_start AND $week_end。
            # 不给 $week_start，公式就只能写死日期，换个周就得改领域包。
            base["week_start"] = spec.window.stat_week_start
            base["week_end"] = spec.window.stat_week_end
            base["period"] = spec.window.stat_week_start[:7]
        # 统一区间参数：week 与 month 共用同一套周期指标（见 docs/12 7.3）。
        # 指标公式只写 BETWEEN $period_start AND $period_end，
        # 窗口是周还是月由编译器决定，领域包不必定义两遍。
        start, end = self._period_bounds(spec)
        if start and end:
            base["period_start"] = start
            base["period_end"] = end
        base["window_end"] = self._window_end(spec)

        # 按（实体, 窗口语义）分组——这是正确性的必要条件，不是优化。
        # 同一实体的「按日指标」与「累计指标」上界不同：
        #   按日 → 窗口末日（昨天的 23:59:59）
        #   累计 → 业务时点（此刻为止）
        # 混在一组会让其中一类算错。
        groups: dict[tuple[str, str], list[MetricDef]] = {}
        for mid in spec.metrics:
            metric = self.registry.get(mid)
            groups.setdefault((metric.entity, metric.window), []).append(metric)

        queries: list[CompiledQuery] = []
        for (entity, window), metrics in groups.items():
            queries.append(
                self._compile_group(entity, window, metrics, spec, base, warnings, policy)
            )

        return CompiledBundle(queries=queries, warnings=warnings)

    def _bind(self, sql: str, params: dict[str, Any]) -> dict[str, Any]:
        """只保留 SQL 里实际出现的命名参数。

        DuckDB 对「多传的参数」是报错而不是忽略
        （Parameter argument/count mismatch），
        而同一个 spec 里不同实体的 SQL 用到的参数并不相同
        （按日窗口用 $biz_date，累计指标只用 $biz_now）。
        所以必须按占位符裁剪，否则一组指标里只要有累计指标就会整体失败。
        """
        used = set(re.findall(r"\$([A-Za-z_][A-Za-z0-9_]*)", sql))
        missing = used - set(params)
        if missing:
            raise CompileError(f"SQL 引用了未提供的参数：{sorted(missing)}")
        return {k: v for k, v in params.items() if k in used}

    def _compile_group(
        self,
        entity: str,
        window: str,
        metrics: list[MetricDef],
        spec: QuerySpec,
        base: dict[str, Any],
        warnings: list[str],
        policy: RoleContext | None = None,
    ) -> CompiledQuery:
        view = entity.replace(".", "_")
        alias = alias_of(view)
        params = dict(base)

        # ---- 维度：必须与实体匹配 ----
        dims: list[str] = []
        for dim in spec.dimensions:
            spec_dim = DIMENSIONS.get(dim)
            if spec_dim is None:
                raise CompileError(f"不支持的维度：{dim}")
            expr, dim_view = spec_dim
            if dim_view and dim_view != view:
                raise CompileError(
                    f"维度 {dim} 属于 {dim_view}，不能用于 {view} 的指标；"
                    f"请拆成两次查询"
                )
            dims.append(expr)

        # ---- 选择列 ----
        selects: list[str] = []
        for idx, expr in enumerate(dims):
            selects.append(f"{expr} AS {self._dim_name(idx, spec.dimensions)}")
        for m in metrics:
            # 比率类指标声明 null_if_empty：没有数据时保持 NULL（「不适用」），
            # 不补 0。补 0 会让「分母为零」显示成 0.00%，与「产量为零」混为一谈。
            if m.null_if_empty:
                selects.append(f"{m.formula} AS {m.id}")
            else:
                selects.append(f"COALESCE({m.formula}, 0) AS {m.id}")

        # ---- WHERE ----
        where: list[str] = []
        # 时间窗口：指标公式里已含 = $biz_date，这里只做「越界防护」。
        # 累计指标（window=none）用业务时点作上界；按日指标用窗口末日。
        where.extend(self._guard_actual_time(metrics, window))

        # 权限行过滤：在数据层强制，不依赖提示词
        if policy is not None and policy.row_filter:
            where.append(f"({policy.row_filter})")
            for k, v in policy.row_params.items():
                params[k] = v
        # 受限过滤（白名单字段，参数化）
        for fname, value in spec.filters.items():
            if value is None:
                continue
            key = f"f_{fname}"
            params[key] = value
            where.append(f"CAST({alias}.{fname} AS VARCHAR) = CAST(${key} AS VARCHAR)")

        sql = f"SELECT {', '.join(selects)}\n  FROM {view} AS {alias}"
        if where:
            sql += "\n  WHERE " + "\n    AND ".join(where)
        if dims:
            sql += "\n  GROUP BY " + ", ".join(str(i + 1) for i in range(len(dims)))
            sql += "\n  ORDER BY " + ", ".join(str(i + 1) for i in range(len(dims)))
        sql += f"\n  LIMIT {int(spec.limit)}"

        return CompiledQuery(
            entity=entity,
            sql=sql,
            params=self._bind(sql, params),
            metrics=metrics,
            dimensions=list(spec.dimensions),
        )

    def _dim_name(self, idx: int, dims: list[str]) -> str:
        """分组列的别名。

        DuckDB 允许 `AS "中文"`，但为便于程序取数，统一用 dim_0/dim_1，
        真正的维度名由调用方按位置还原。
        """
        return f"dim_{idx}"

    def _period_bounds(self, spec: QuerySpec) -> tuple[str | None, str | None]:
        """周期区间（含首尾），供 $period_start / $period_end。

        只对周/月窗口有意义；其它窗口返回 (None, None)，此时参数不注入。
        月跨 `calendar.monthrange` 取真实月末，避免把 2 月写成 30 日。
        """
        kind = spec.window.kind
        if kind == "week":
            return spec.window.stat_week_start, spec.window.stat_week_end
        if kind in {"month", "period"}:
            period = spec.window.stat_period
            try:
                year, month = (int(x) for x in period.split("-"))
            except ValueError:
                return None, None
            last_day = calendar.monthrange(year, month)[1]
            return f"{period}-01", f"{period}-{last_day:02d}"
        return None, None

    def _window_end(self, spec: QuerySpec) -> str:
        """时间窗口的右边界。

        为什么不直接用业务时点
        ----------------------
        看「昨天」的报表时，业务时点仍是今天 08:30。
        如果拿它当上界，昨天 14:00 的出库就会被挡掉，昨日发货量恒为 0 —— 这是错的。

        正确语义：上界 = min(业务时点, 窗口末日)。
          * 看今天 → 业务时点（今天还没过完，只能看到此刻为止）
          * 看昨天 → 昨天 23:59:59（那天已经过完）
          * 看某月 → 若该月已过完则月末，否则业务时点
        """
        as_of = spec.window.as_of
        biz_date = as_of[:10]
        tz = as_of[19:] if len(as_of) > 19 else ""

        if spec.window.kind == "day":
            stat = spec.window.stat_date
            if stat < biz_date:
                # 看过去某天：那天已经过完，上界是当天 23:59:59
                return f"{stat} 23:59:59{tz}"
            return as_of

        if spec.window.kind in {"month", "period"}:
            period = spec.window.stat_period
            if period < as_of[:7]:
                year, month = (int(x) for x in period.split("-"))
                last_day = calendar.monthrange(year, month)[1]
                return f"{period}-{last_day:02d} 23:59:59{tz}"
            return as_of

        if spec.window.kind == "week":
            # 与 month 同理：整周过完才用周日 23:59:59；本周含今天则用业务时点。
            week_end = spec.window.stat_week_end
            if week_end < biz_date:
                return f"{week_end} 23:59:59{tz}"
            return as_of

        return as_of

    def _guard_actual_time(self, metrics: list[MetricDef], window: str) -> list[str]:
        """越界防护：`actual` 类时间字段不得晚于「窗口上界」。

        上界怎么选：
          * window=none（累计指标，如「当前可发货」）→ 业务时点，表「此刻为止」
          * window=day/month → 窗口末日，表「那天/那月过完为止」

        这一层是纵深防御：即使有人改公式时漏了时间条件，
        也不会把业务时点之后的数据算进来。
        """
        bound = "$biz_now" if window == "none" else "$window_end"
        parts: list[str] = []
        seen: set[str] = set()
        for m in metrics:
            f = m.time_field
            if not f or f in seen:
                continue
            seen.add(f)
            if self._time_kind_of(m.entity, f) != "actual":
                continue
            parts.append(f"CAST({f} AS TIMESTAMPTZ) <= CAST({bound} AS TIMESTAMPTZ)")
        return parts

    def _time_kind_of(self, entity: str, field_name: str) -> str:
        """取某个时间字段的语义（actual / planned）。

        必须按「字段」判断而不是按「实体」判断：
        订单表里 order_date 是已发生，planned_ship_date 是计划承诺日。
        若把计划日当已发生，它会被 `<= 业务时点` 挡掉，当天计划发货量恒为 0。
        """
        ent = self.pack.entity(entity)
        if ent is None:
            return "actual"
        return ent.kind_of(field_name)

    # ============ 执行 ============

    def run(
        self, spec: QuerySpec, engine: DataEngine, policy: RoleContext | None = None
    ) -> tuple[list[MetricValue], list[dict[str, Any]], Evidence]:
        bundle = self.compile(spec, policy=policy)

        # 身份行过滤引用的列必须存在。缺列时 SQL 会抛 BinderException，
        # 用户只看到「查询失败」；这里提前给出可读的拒答原因。
        if policy is not None and policy.row_filter:
            self._assert_row_filter_columns(bundle, engine, policy)

        evidence = Evidence(
            as_of=spec.window.as_of,
            data_version=engine.data_version(),
            data_time=engine.data_time(),
            sources=self._sources(bundle, engine),
        )

        values: list[MetricValue] = []
        table: list[dict[str, Any]] = []

        for q in bundle.queries:
            try:
                cols, rows = engine.query(q.sql, q.params)
            except Exception as exc:  # noqa: BLE001 - 统一转成可解释的执行错误
                raise ExecutionError(
                    f"查询 {q.entity} 失败：{exc}\nSQL:\n{q.sql}"
                ) from exc

            for row in rows:
                record = dict(zip(cols, row, strict=False))
                table.append(record)

            for m in q.metrics:
                idx = cols.index(m.id) if m.id in cols else None
                if idx is None:
                    values.append(
                        MetricValue(
                            metric_id=m.id,
                            name=m.name,
                            value=None,
                            unit=m.unit,
                            status="no_data",
                            note="查询未返回该指标",
                            rule_id=m.rule_id,
                            evidence=evidence,
                        )
                    )
                    continue

                if q.dimensions and len(rows) > 1:
                    # 分组模式：不在这里给单一总值，由报表自行读取 table
                    continue

                cell = rows[0][idx] if rows else None
                values.append(
                    MetricValue(
                        metric_id=m.id,
                        name=m.name,
                        value=round(float(cell), 2) if cell is not None else None,
                        unit=m.unit,
                        status="ok" if cell is not None else "no_data",
                        rule_id=m.rule_id,
                        evidence=evidence,
                    )
                )

        return values, table, evidence

    def _assert_row_filter_columns(
        self, bundle: CompiledBundle, engine: DataEngine, policy: RoleContext
    ) -> None:
        """绑线/本人过滤引用的列，在被查实体里必须存在。

        若某个实体没有 `line_id`（如 OA 流程配置），行过滤无法收窄可见范围。
        此时**不能静默放行**（等于把整张表给绑线身份），也不能让它崩成
        BinderException——那只会显示「查询失败」。所以明确拒答并说明是
        哪个实体缺哪一列。
        """
        columns = re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*=", policy.row_filter or "")
        for q in bundle.queries:
            view = q.entity.replace(".", "_")
            try:
                existing = {name for name, _type in engine.columns(view)}
            except Exception:  # noqa: BLE001 - 视图不存在的错误留给执行环节
                continue
            for col in columns:
                if col not in existing:
                    raise PermissionDenied(
                        f"row_filter:{col}",
                        policy.role_id,
                        target=f"{q.entity} 没有 {col} 列，无法按身份收窄可见范围",
                    )

    def _sources(self, bundle: CompiledBundle, engine: DataEngine) -> list[SourceRef]:
        refs: list[SourceRef] = []
        seen: set[str] = set()
        for q in bundle.queries:
            for m in q.metrics:
                if m.view in seen:
                    continue
                seen.add(m.view)
                file = engine.file_of(m.view)
                if file is None:
                    continue
                system, entity = m.entity.split(".", 1)
                refs.append(SourceRef(system=system.upper(), entity=entity, file=file.name))
        return refs