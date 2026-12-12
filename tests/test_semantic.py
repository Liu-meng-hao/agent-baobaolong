"""语义层测试：编译器的正确性约束。

这一层最重要的是「三条不能违反的性质」：
1. 指标必须按（实体, 窗口）分组编译——否则叉乘会算错；
2. 参数必须按占位符裁剪——否则 DuckDB 直接报错；
3. 时间语义必须按「字段」判断——否则计划日期会被业务时点挡掉。
"""

from __future__ import annotations

import pytest

from data.engine import DataEngine
from data.pack import PackSpec
from semantic.compiler import (
    CompileError,
    Compiler,
    alias_of,
)
from semantic.query import QuerySpec, TimeWindow
from semantic.registry import MetricRegistry

PACK_DIR = "packs/default"
BIZ = "2026-09-16T08:30:00+08:00"


@pytest.fixture(scope="module")
def pack() -> PackSpec:
    return PackSpec.load(PACK_DIR)


@pytest.fixture(scope="module")
def registry(pack: PackSpec) -> MetricRegistry:
    return MetricRegistry.from_pack(pack)


@pytest.fixture(scope="module")
def compiler(pack: PackSpec, registry: MetricRegistry) -> Compiler:
    return Compiler(registry, pack)


@pytest.fixture(scope="module")
def engine(pack: PackSpec):
    e = DataEngine(pack)
    yield e
    e.close()


# ============ 注册表 ============


def test_registry_loads_metrics(registry: MetricRegistry):
    ids = [m.id for m in registry.all()]
    for expected in (
        "planned_ship_orders",
        "shipped_orders",
        "finished_passed_orders",
        "ready_to_ship_orders",
        "pending_verify_orders",
    ):
        assert expected in ids


def test_metric_has_rule_doc(registry: MetricRegistry):
    """口径原文是报表脚注与工具描述的来源，不能为空。"""
    for m in registry.all():
        assert m.rule_doc, f"指标 {m.id} 缺 rule_doc"


def test_metric_scope_declared(registry: MetricRegistry):
    for m in registry.all():
        assert m.scope, f"指标 {m.id} 缺 scope（权限域）"


def test_unknown_metric_raises(registry: MetricRegistry):
    with pytest.raises(KeyError):
        registry.get("no_such_metric")


# ============ 别名契约 ============


def test_alias_map_avoids_sql_reserved_words():
    """`erp_order` 不能推导成 `order`——那是 SQL 保留字。"""
    assert alias_of("erp_order") == "ord"
    assert alias_of("mes_work_order") == "wo"
    assert alias_of("erp_shipment") == "shipment"


def test_formula_aliases_match_from_clause(compiler: Compiler):
    """公式里用的别名必须与 FROM 子句一致，否则会静默拼出错误 SQL。"""
    spec = QuerySpec(
        metrics=["planned_ship_orders", "shipped_orders", "ready_to_ship_orders"],
        window=TimeWindow(kind="day", as_of=BIZ, date="2026-09-16"),
    )
    bundle = compiler.compile(spec)
    for q in bundle.queries:
        expected_alias = alias_of(q.entity.replace(".", "_"))
        assert f"AS {expected_alias}" in q.sql, f"[{q.entity}] 别名不一致"


# ============ 分组：正确性的必要条件 ============


def test_metrics_grouped_by_entity_and_window(compiler: Compiler):
    """跨实体、跨窗口的指标必须拆成多条查询。

    第一版把七个指标塞进一条 SQL，结果
    planned_ship_qty 被出库表的时间条件过滤成 0，且订单×出库产生叉乘。
    """
    spec = QuerySpec(
        metrics=[
            "planned_ship_orders",   # erp.order  / day
            "shipped_orders",        # erp.shipment / day
            "pending_verify_orders",  # erp.shipment / none
        ],
        window=TimeWindow(kind="day", as_of=BIZ, date="2026-09-16"),
    )
    bundle = compiler.compile(spec)
    keys = {(q.entity, tuple(m.id for m in q.metrics)) for q in bundle.queries}
    # 3 个指标分成 3 组：两个实体各一组，erp.shipment 因窗口不同再拆一组
    assert len(bundle.queries) == 3, f"分组数不对：{keys}"


def test_no_cartesian_product(compiler: Compiler):
    """任何一条 SQL 里不应出现 JOIN——本层不做多表联查。"""
    spec = QuerySpec(
        metrics=["planned_ship_orders", "shipped_orders", "ready_to_ship_orders"],
        window=TimeWindow(kind="day", as_of=BIZ, date="2026-09-16"),
    )
    for q in compiler.compile(spec).queries:
        assert " JOIN " not in q.sql.upper(), f"[{q.entity}] 出现了 JOIN，可能产生叉乘"


def test_row_filter_without_column_is_refused(compiler: Compiler, engine: DataEngine):
    """身份行过滤引用的列不存在时，明确拒答而不是崩成 BinderException。

    `owner = $actor` 是员工的身份过滤；erp.order 只有 sales_owner、没有 owner。
    这时既不能静默放行（等于把整张订单表给员工），也不该让用户看到
    「查询失败」——要说明是哪个实体缺哪一列。
    """
    from semantic.policy import PermissionDenied, RoleContext

    policy = RoleContext(
        role_id="employee",
        label="普通员工",
        scopes={"ops.read"},
        row_filter="owner = $actor",
        row_params={"actor": "刘洋"},
    )
    spec = QuerySpec(
        metrics=["planned_ship_orders"],
        window=TimeWindow(kind="day", as_of=BIZ, date="2026-09-16"),
    )
    with pytest.raises(PermissionDenied) as exc:
        compiler.run(spec, engine, policy=policy)
    assert exc.value.scope == "row_filter:owner"
    assert "erp.order" in (exc.value.target or "")
    assert "owner" in (exc.value.target or "")


# ============ 参数绑定 ============


def test_params_are_pruned_to_placeholders(compiler: Compiler):
    """DuckDB 对多传的参数报错，因此必须按占位符裁剪。"""
    spec = QuerySpec(
        metrics=["planned_ship_orders", "ready_to_ship_orders"],
        window=TimeWindow(kind="day", as_of=BIZ, date="2026-09-16"),
    )
    for q in compiler.compile(spec).queries:
        for key in q.params:
            assert f"${key}" in q.sql, f"[{q.entity}] 多余参数 {key}"


def test_compile_rejects_unknown_metric(compiler: Compiler):
    spec = QuerySpec(
        metrics=["not_a_metric"],
        window=TimeWindow(kind="day", as_of=BIZ),
    )
    with pytest.raises(CompileError):
        compiler.compile(spec)


def test_compile_rejects_bad_filter_field(compiler: Compiler):
    spec = QuerySpec(
        metrics=["planned_ship_orders"],
        window=TimeWindow(kind="day", as_of=BIZ),
        filters={"evil_column": "x"},
    )
    with pytest.raises(CompileError):
        compiler.compile(spec)


def test_compile_rejects_cross_entity_dimension(compiler: Compiler):
    """维度属于另一个实体时必须报错，不能硬拼出错误 SQL。"""
    spec = QuerySpec(
        metrics=["planned_ship_orders"],       # erp.order
        window=TimeWindow(kind="day", as_of=BIZ),
        dimensions=["workshop"],                # mes.work_order
    )
    with pytest.raises(CompileError):
        compiler.compile(spec)


# ============ 时间语义：字段级 ============


def test_planned_time_not_guarded_by_business_now(compiler: Compiler):
    """`planned_ship_date` 是计划时间，不得被 `<= 业务时点` 挡掉。

    这个坑很隐蔽：计划发货日通常在订单日之后，如果当成「已发生」，
    当天的计划发货量恒为 0，而报表看起来「没报错」。
    """
    spec = QuerySpec(
        metrics=["planned_ship_orders"],
        window=TimeWindow(kind="day", as_of=BIZ, date="2026-09-16"),
    )
    sql = compiler.compile(spec).queries[0].sql
    assert "planned_ship_date AS TIMESTAMPTZ" not in sql


def test_actual_time_is_guarded(compiler: Compiler):
    """`ship_date` 是已发生，必须加 `<= 窗口上界` 的纵深防御。"""
    spec = QuerySpec(
        metrics=["shipped_orders"],
        window=TimeWindow(kind="day", as_of=BIZ, date="2026-09-16"),
    )
    sql = compiler.compile(spec).queries[0].sql
    assert "ship_date AS TIMESTAMPTZ" in sql
    assert "$window_end" in sql


def test_window_end_for_past_day_is_day_end(compiler: Compiler):
    """看昨天时上界应是昨天 23:59:59，而不是今天 08:30。

    否则昨天下午的出库会被挡掉，昨日发货量算成 0。
    """
    spec = QuerySpec(
        metrics=["shipped_orders"],
        window=TimeWindow(kind="day", as_of=BIZ, date="2026-09-15"),
    )
    q = compiler.compile(spec).queries[0]
    assert q.params["window_end"].startswith("2026-09-15 23:59:59")


def test_window_end_for_today_is_business_now(compiler: Compiler):
    spec = QuerySpec(
        metrics=["shipped_orders"],
        window=TimeWindow(kind="day", as_of=BIZ, date="2026-09-16"),
    )
    q = compiler.compile(spec).queries[0]
    assert q.params["window_end"] == BIZ


# ============ 执行与溯源 ============


def test_execution_matches_manifest(compiler: Compiler, engine: DataEngine):
    import json
    from pathlib import Path

    manifest = json.loads(
        (Path(PACK_DIR) / "data" / "_manifest.json").read_text(encoding="utf-8")
    )
    exp = manifest["expectations"]["ops"]

    spec = QuerySpec(
        metrics=[
            "planned_ship_orders",
            "shipped_orders",
            "finished_passed_on_day",
            "ready_to_ship_orders",
            "pending_verify_orders",
        ],
        window=TimeWindow(kind="day", as_of=BIZ, date="2026-09-16"),
    )
    values, _, evidence = compiler.run(spec, engine)
    got = {v.metric_id: v.value for v in values}

    assert got["planned_ship_orders"] == exp["2026-09-16"]["planned_ship_orders"]
    assert got["shipped_orders"] == exp["2026-09-16"]["shipped_orders"]
    assert got["finished_passed_on_day"] == exp["2026-09-16"]["finished_passed_on_day"]
    assert got["ready_to_ship_orders"] == exp["ready_to_ship_orders"]
    assert got["pending_verify_orders"] == exp["verify_pending_orders"]

    assert evidence.data_version
    assert evidence.as_of == BIZ
    assert evidence.sources, "溯源清单不能为空"


def test_dimension_grouping(compiler: Compiler, engine: DataEngine):
    spec = QuerySpec(
        metrics=["planned_ship_orders"],
        window=TimeWindow(kind="all", as_of=BIZ),
        dimensions=["customer_code"],
    )
    _, table, _ = compiler.run(spec, engine)
    assert table, "分组查询应有行"
    assert "dim_0" in table[0]
    # 分组时不应给出单一总值（那样会误导）
    total = sum(r["planned_ship_orders"] for r in table)
    assert total > 0