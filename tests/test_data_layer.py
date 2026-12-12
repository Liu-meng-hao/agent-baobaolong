"""P1 数据层测试：领域包加载、DuckDB 引擎、数据体检器。

这一层的价值不在「能读文件」，而在三件事：
1. 领域包加载时就把引用错误暴露出来（而不是比赛中段）；
2. 引擎的 data_version 会随数据变化——这是「改数据源后重问」的地基；
3. 体检器只报真问题，不制造噪音（planned 时间、正常未匹配都不算异常）。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from data.engine import DataEngine
from data.pack import PackSpec
from data.profile import profile_pack

PACK_DIR = Path(__file__).resolve().parent.parent / "packs" / "default"
BIZ = "2026-09-16T08:30:00+08:00"


@pytest.fixture(scope="module")
def pack() -> PackSpec:
    if not (PACK_DIR / "sources.yaml").exists():
        pytest.skip("领域包不存在")
    return PackSpec.load(PACK_DIR)


@pytest.fixture(scope="module")
def engine(pack: PackSpec):
    e = DataEngine(pack)
    yield e
    e.close()


# ============ 领域包加载 ============


def test_pack_loads_without_errors(pack: PackSpec):
    assert not pack.errors, f"领域包有错误：{pack.errors}"
    assert pack.name == "default"


def test_all_entities_registered(pack: PackSpec):
    refs = pack.entity_refs()
    for expected in ("erp.order", "erp.shipment", "mes.work_order", "oa.approval"):
        assert expected in refs, f"缺少实体 {expected}"


def test_join_keys_parsed(pack: PackSpec):
    """YAML 会把裸键 on 解析成布尔 True，加载器必须兼容。"""
    assert pack.joins
    for j in pack.joins:
        assert j.on, f"join {j.left}→{j.right} 关联字段为空（疑似 YAML 键解析问题）"
        assert all(k == "order_no" for k in j.on)


def test_business_now_from_pack(pack: PackSpec):
    assert pack.business_now and pack.business_now.startswith("2026-09-16")


# ============ 引擎 ============


def test_views_registered(engine: DataEngine):
    assert len(engine.views) >= 9
    assert "erp_order" in engine.views


def test_row_counts(engine: DataEngine):
    assert engine.count("erp_order") == 243
    assert engine.count("oa_approval") == 197
    assert engine.count("erp_gl_entry") == 42


def test_data_version_is_deterministic(engine: DataEngine):
    a = engine.data_version()
    b = engine.data_version()
    assert a == b and len(a) == 16


def test_data_version_changes_when_file_changes(pack: PackSpec, tmp_path: Path):
    """数据版本必须随文件内容变化——这是缓存失效与「重新取数」的判定依据。"""
    copied = tmp_path / "pack"
    shutil.copytree(pack.dir, copied, ignore=shutil.ignore_patterns("*.xlsx"))

    e1 = DataEngine(PackSpec.load(copied))
    v1 = e1.data_version()
    e1.close()

    target = copied / "data" / "erp" / "order.json"
    rows = json.loads(target.read_text(encoding="utf-8"))
    rows[0]["status"] = "__changed__"
    target.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    e2 = DataEngine(PackSpec.load(copied))
    v2 = e2.data_version()
    e2.close()

    assert v1 != v2, "数据变了但版本未变，缓存将无法失效"


def test_query_returns_rows(engine: DataEngine):
    cols, rows = engine.query("SELECT order_no, status FROM erp_order LIMIT 3")
    assert cols == ["order_no", "status"]
    assert len(rows) == 3


def test_parameterized_query_blocks_injection(engine: DataEngine):
    """参数化查询：注入串应被当作字面值，而不是 SQL 片段。"""
    evil = "x' OR '1'='1"
    n = engine.scalar("SELECT COUNT(*) FROM erp_order WHERE status = ?", [evil])
    assert n == 0


def test_cross_source_join(engine: DataEngine):
    _, rows = engine.query(
        """
        SELECT o.order_no, s.shipment_no
        FROM erp_order o LEFT JOIN erp_shipment s USING (order_no)
        WHERE o.order_no = 'SO-202603-0005'
        """
    )
    assert rows, "跨源 join 应至少命中一行"
    assert rows[0][1] is not None


# ============ 体检器：不制造噪音 ============


def test_profiler_runs(pack: PackSpec):
    report = profile_pack(pack, business_now=BIZ)
    assert len(report.entities) == 9
    assert report.data_version


def test_profiler_health_is_high(pack: PackSpec):
    report = profile_pack(pack, business_now=BIZ)
    assert report.health["score"] == 1.0, (
        f"健康检查未全过：{[c for c in report.health['checks'] if not c['ok']]}"
    )


def test_profiler_does_not_flag_planned_time(pack: PackSpec):
    """planned 时间在未来是正常的，不得报为异常。"""
    report = profile_pack(pack, business_now=BIZ)
    by_ref = {e.ref: e for e in report.entities}

    op = by_ref["mes.operation"]
    assert op.time_kind == "planned"
    assert op.time_beyond_biz > 0, "测试前提：工序应有未来计划时间"

    bad = [t for t in report.advice if t.startswith("mes.operation") and "晚于业务时点" in t]
    assert not bad, f"planned 时间被误报为越界：{bad}"


def test_profiler_flags_actual_time_beyond(pack: PackSpec):
    """actual 时间晚于业务时点必须报出来（这是真脏数据）。"""
    report = profile_pack(pack, business_now=BIZ)
    by_ref = {e.ref: e for e in report.entities}
    order = by_ref["erp.order"]
    assert order.time_beyond_biz == 4
    assert any("erp.order" in t and "晚于业务时点" in t for t in report.advice)


def test_profiler_detects_duplicate_key(pack: PackSpec):
    report = profile_pack(pack, business_now=BIZ)
    order = next(e for e in report.entities if e.ref == "erp.order")
    assert order.key_duplicates == 1
    assert order.key_unique is False


def test_profiler_join_uses_declared_expectation(pack: PackSpec):
    """订单→出库 70% 是正常业务状态，不应因固定阈值被判低。"""
    report = profile_pack(pack, business_now=BIZ)
    join = next(j for j in report.joins if j.right == "erp.shipment")
    assert 0.60 <= join.match_rate <= 0.80
    assert join.expect_ok is True, f"正常命中率被判异常：{join.findings}"


def test_profiler_detects_null_heavy_column(pack: PackSpec):
    report = profile_pack(pack, business_now=BIZ)
    assert any("oa.approval" in t and "空值率高" in t for t in report.advice)


# ============ 溯源对象 ============


def test_metric_value_never_fills_missing_with_zero():
    """缺失必须是 None，不能是 0——题面明确要求「不得凭空补值」。"""
    from data.provenance import Evidence, MetricValue

    mv = MetricValue(
        metric_id="x",
        name="测试指标",
        value=None,
        status="no_data",
        evidence=Evidence(as_of=BIZ, data_version="abc"),
    )
    assert mv.value is None
    assert mv.status == "no_data"
    assert mv.evidence.sources == []


def test_evidence_carries_sources():
    from data.provenance import Evidence, MetricValue, SourceRef

    ev = Evidence(
        as_of=BIZ,
        data_version="abc",
        data_time="2026-09-16T08:00:00+08:00",
        sources=[
            SourceRef(system="ERP", entity="order", file="erp/order.json", row=1, key="SO-1")
        ],
    )
    mv = MetricValue(metric_id="x", name="测试", value=1.0, evidence=ev)
    dumped = mv.model_dump()
    assert dumped["evidence"]["sources"][0]["system"] == "ERP"
    assert dumped["evidence"]["sources"][0]["key"] == "SO-1"