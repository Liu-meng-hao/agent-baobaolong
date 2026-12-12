"""万新电气领域包回归：P0 清洗结果 + P1 周期报表期望值。

这两个模块是新题验收时**逐项对数**的对象，所以断言必须精确到个位与两位小数，
不接受「大致相等」。期望值来源：docs/12 第五节 + KN-01 v2 +《数据字典》。

一处**显式分歧**（已在下面用单独用例锁定）
------------------------------------------
docs/12 第五节写「统一周报未报 2 条」，但 KN-01 v2 §1.3 规定：

    应报无日报或只有草稿为**未报**；
    已提交待审或退回待改为**未通过审核**。

本领域包按制度实现，故该周是 未报 1 / 未通过审核 1。
两份口径的「已通过 8 / 应报 10」完全一致，差的只是这 1 条 submitted
究竟算「未报」还是「未过审」——按制度它必须算未过审。
`test_week_missing_vs_unapproved_split` 就是为这件事写的。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PACK_DIR = ROOT / "packs" / "wx"
AS_OF = "2026-12-06T23:59:59+08:00"


# --------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pack():
    from data.pack import PackSpec

    spec = PackSpec.load(PACK_DIR)
    assert spec.errors == [], f"领域包加载错误：{spec.errors}"
    assert spec.warnings == [], f"领域包加载告警：{spec.warnings}"
    return spec


@pytest.fixture(scope="module")
def engine(pack):
    from data.engine import DataEngine

    eng = DataEngine(pack)
    yield eng
    eng.close()


@pytest.fixture(scope="module")
def ctx(pack, engine):
    from reports.base import ReportContext
    from semantic.compiler import Compiler
    from semantic.registry import MetricRegistry

    registry = MetricRegistry.from_pack(pack)
    return ReportContext(
        pack=pack,
        registry=registry,
        compiler=Compiler(registry, pack),
        engine=engine,
        as_of=AS_OF,
        stat_date="2026-12-06",
    )


def _week(ctx, day: str = "2026-12-02", line: str | None = None, detail_limit: int = 0):
    from reports.period import build_period_report

    return build_period_report(
        ctx, kind="week", period_value=day, line=line, detail_limit=detail_limit
    )


def _month(ctx, period: str, line: str | None = None):
    from reports.period import build_period_report

    return build_period_report(ctx, kind="month", period_value=period, line=line)


# ==========================================================================
# P0：清洗层
# ==========================================================================


def test_cleaned_row_counts(engine):
    """清洗后行数：日报 260、日历 378、ERP 61、OA 6（docs/12 6.4 的验收点）。"""
    assert engine.count("mes_产线日报与应报日历") == 260  # 272 行原始，去重 12 行
    assert engine.count("cal_产线日报与应报日历") == 378
    assert engine.count("erp_ERP工单计划") == 61
    assert engine.count("oa_OA流程配置") == 6


def test_cleaned_line_and_status(engine):
    """产线归一为 A/B；状态中文映射后只剩 approved / submitted 两种。"""
    _, rows = engine.query(
        "SELECT line_id, COUNT(*) FROM mes_产线日报与应报日历 GROUP BY 1 ORDER BY 1"
    )
    assert rows == [("A", 130), ("B", 130)]

    _, rows = engine.query(
        "SELECT status, COUNT(*) FROM mes_产线日报与应报日历 GROUP BY 1 ORDER BY 1"
    )
    # 251 已通过 + 9 待审核（data字典「预置日报标准化后只使用 submitted 与 approved」）
    assert rows == [("approved", 251), ("submitted", 9)]


def test_cleaned_date_is_date_not_string(engine):
    """日期统一成 DATE：8 个 `YYYY/MM/DD` 文本必须在清洗后消失。

    这条特别重要——直接对 Excel 读，日期是 Excel 序列值或文本混存，
    字符串比较会得到错误的区间结果（如 "2026/12/04" > "2026-12-04"）。
    """
    _, rows = engine.query("SELECT typeof(date) FROM mes_产线日报与应报日历 LIMIT 1")
    assert rows[0][0] == "DATE"

    _, rows = engine.query(
        "SELECT COUNT(*) FROM mes_产线日报与应报日历 WHERE CAST(date AS VARCHAR) LIKE '%/%'"
    )
    assert rows[0][0] == 0


def test_cleaned_calendar_required(engine):
    """免报日 108 条、应报日 270 条；required 必须是真 BOOLEAN。"""
    _, rows = engine.query(
        "SELECT required, COUNT(*) FROM cal_产线日报与应报日历 GROUP BY 1 ORDER BY 1"
    )
    assert rows == [(False, 108), (True, 270)]
    _, type_rows = engine.query("SELECT typeof(required) FROM cal_产线日报与应报日历 LIMIT 1")
    assert type_rows[0][0] == "BOOLEAN"


def test_dedup_keeps_one_row_per_business_key(engine):
    """「先归一再去重」：原文件有 12 个同键组（差在 `A线` / `YYYY/MM/DD` 写法）。"""
    _, rows = engine.query(
        """
        SELECT COUNT(*) FROM (
          SELECT date, line_id FROM mes_产线日报与应报日历
          GROUP BY 1, 2 HAVING COUNT(*) > 1
        )
        """
    )
    assert rows[0][0] == 0


def test_data_time_is_report_date(engine):
    """数据截至必须非空，且等于日报里最新的业务日期。

    素材没有 updated_at，若源不声明 data_time_field，`engine.data_time()` 恒为
    None，报表头就打印「数据截至 None」——读者无法判断这份周报的数据新到哪天，
    违反 reports/base.py「必须标数据时间」的契约。日报的 date 是唯一能证明
    「数据到哪一天」的列，故在 sources.yaml 显式声明它。
    """
    assert engine.data_time() == "2026-12-04"


def test_profile_health_is_clean(pack):
    """P0 验收：体检 5/5、零 error、关联命中率达标（docs/12 §6.4）。

    这条把 `agentctl profile --pack wx` 的结论固化进测试：
    后续加源、改清洗、加角色时，只要体检掉分或关联命中率跌破声明区间，
    这里会先炸，而不是等到现场演示才发现领域包接不进来。
    """
    from data.profile import profile_pack

    rep = profile_pack(pack)

    assert rep.health["passed"] == rep.health["total"], [
        c for c in rep.health["checks"] if not c["ok"]
    ]
    assert rep.health["score"] == 1.0
    assert rep.data_time == "2026-12-04"

    # 日报 ↔ 应报日历：260 必须全部命中，且落在领域包声明的区间内
    assert len(rep.joins) == 1
    join = rep.joins[0]
    assert (join.left_rows, join.matched, join.unmatched) == (260, 260, 0)
    assert join.match_rate == 1.0
    assert join.expect_ok is True


def test_erp_status_split(engine):
    """ERP 53 张有效 + 8 张已取消；有效件数 31220。"""
    _, rows = engine.query(
        "SELECT status, COUNT(*), SUM(order_qty) FROM erp_ERP工单计划 GROUP BY 1 ORDER BY 1"
    )
    assert rows == [("active", 53, 31220), ("cancelled", 8, 3195)]


# ==========================================================================
# P1：统一周报 2026-11-30 ~ 2026-12-06（两线合计）
# ==========================================================================


def test_week_window_is_monday_to_sunday(ctx):
    """周窗口按周一~周日切：传周三 12-02，仍归到 11-30（周一）~ 12-06（周日）。"""
    from semantic.query import TimeWindow

    w = TimeWindow(kind="week", as_of=AS_OF, week_of="2026-12-02")
    assert w.stat_week_start == "2026-11-30"  # 周一
    assert w.stat_week_end == "2026-12-06"  # 周日
    assert w.week_label == "2026-W49"


def test_week_anchors_on_any_day(ctx):
    """周内任意一天都归到同一周——这是「--week 2026-12-02」能用的前提。

    传周一、周三、周日得到的是同一份报表，标题区间完全相同，
    否则「按某个工作日取周报」会悄悄取到邻周。
    """
    titles = {_week(ctx, day).title for day in ("2026-11-30", "2026-12-02", "2026-12-06")}
    assert len(titles) == 1, f"周内不同日期取到了不同的周：{titles}"
    title = titles.pop()
    assert "2026-11-30" in title
    assert "2026-12-06" in title


def test_week_expected_values(ctx):
    """统一周报逐项对齐 docs/12 第五节。"""
    rep = _week(ctx, "2026-12-02")

    assert rep.value("approved_reports") == 8
    assert rep.value("required_days") == 10
    assert rep.value("planned_qty") == 4865
    assert rep.value("completed_qty") == 4719
    assert rep.value("inspected_qty") == 4568
    assert rep.value("qualified_qty") == 4480
    assert rep.value("completion_rate") == 97.00
    assert rep.value("qualified_rate") == 98.07

    # ERP 与 MES 分列
    assert rep.value("erp_active_orders") == 7
    assert rep.value("erp_active_order_qty") == 2480

    # 比率的来源必须能复算：4719/4865、4480/4568
    assert round(4719 / 4865 * 100, 2) == 97.00
    assert round(4480 / 4568 * 100, 2) == 98.07


def test_week_partial_flag(ctx):
    """已通过 8 < 应报 10 → 必须有「部分数据」标注，且写进 warnings。"""
    rep = _week(ctx, "2026-12-02")
    assert rep.value("partial_data") == 1.0
    assert rep.metric("partial_data").unit == "bool"
    assert any("部分数据" in w for w in rep.warnings)


def test_week_missing_vs_unapproved_split(ctx):
    """制度口径：未报 1（12-02 A 无日报）/ 未过审 1（12-03 A submitted）。

    docs/12 写「未报 2」，是把 submitted 也并入了未报；
    KN-01 v2 §1.3 明确两者分列，本实现以制度为准。
    这条用例锁住分歧，避免后人「按文档改回去」。
    """
    rep = _week(ctx, "2026-12-02", detail_limit=10)
    assert rep.value("missing_reports") == 1
    assert rep.value("unapproved_reports") == 1

    tags = {(r["date"], r["line_id"], r["tag"]) for r in rep.rows}
    assert ("2026-12-02", "A", "未报") in tags  # 题面「补报 12 月 2 日」的锚点
    assert ("2026-12-03", "A", "未通过审核") in tags  # 题面「主管审核」的锚点


def test_week_sections_order(ctx):
    """题面要求「两组数据分列」：MES 实绩 / ERP 到期工单 / 覆盖情况 三段。"""
    rep = _week(ctx, "2026-12-02")
    assert [s.title for s in rep.sections] == ["MES 实绩", "ERP 到期工单", "覆盖情况"]


def test_week_lines_sum_to_total(ctx):
    """单线相加必须等于两线合计——按线拆数不能丢也不能重。"""
    total = _week(ctx, "2026-12-02")
    a = _week(ctx, "2026-12-02", line="A")
    b = _week(ctx, "2026-12-02", line="B")

    for mid in (
        "planned_qty",
        "completed_qty",
        "inspected_qty",
        "qualified_qty",
        "approved_reports",
        "required_days",
        "erp_active_orders",
        "erp_active_order_qty",
    ):
        assert a.value(mid) + b.value(mid) == total.value(mid), f"指标 {mid} 单线之和不等于合计"

    # 单线周报的标题要写明产线，避免与合计混淆
    assert "A" in a.title and "两线合计" in total.title


# ==========================================================================
# P1：11 月月报 2026-11-01 ~ 2026-11-30（两线合计）
# ==========================================================================


def test_month_expected_values(ctx):
    rep = _month(ctx, "2026-11")

    assert rep.value("approved_reports") == 40
    assert rep.value("required_days") == 42
    assert rep.value("planned_qty") == 27894
    assert rep.value("completed_qty") == 26867
    assert rep.value("inspected_qty") == 26121
    assert rep.value("qualified_qty") == 25740

    assert rep.value("erp_active_orders") == 8
    assert rep.value("erp_active_order_qty") == 4885


def test_month_is_natural_month(ctx):
    """月窗口按自然月，不能被周窗口「周一至周日」的规则污染。

    11 月 1 日是周日、11 月 30 日是周一：若误用周规则，区间会变成
    10-26~11-01 或 11-30~12-06，四项数量与两项比率都会完全不同。
    """
    rep = _month(ctx, "2026-11")
    assert "2026-11-01" in rep.title
    assert "2026-11-30" in rep.title
    assert rep.value("planned_qty") == 27894  # 整月合计，不是某个周


def test_month_rate_from_totals(ctx):
    """月报比率同样用周期合计值相除（不是把日报比率再平均）。"""
    rep = _month(ctx, "2026-11")
    assert rep.value("completion_rate") == round(26867 / 27894 * 100, 2)
    assert rep.value("qualified_rate") == round(25740 / 26121 * 100, 2)


# ==========================================================================
# 边界与契约
# ==========================================================================


def test_rate_none_means_not_applicable(ctx):
    """分母为零 → value=None 且注明「不适用」，绝不补 0。

    「没有数据」与「产量为零」是两件事：前者不该显示成 0.00%，
    否则读者会把一段没填报的月份当成「生产停摆」。
    """
    rep = _month(ctx, "2026-01")  # 数据从 2026-06-01 起，1 月完全无日报
    assert rep.value("completion_rate") is None  # 分母为零 → 不适用，而不是 0.0
    rate = rep.metric("completion_rate")
    assert rate is not None and rate.note and "不适用" in rate.note


def test_beyond_cutoff_not_counted(ctx):
    """12-06 之后的数据不进入统计（《数据字典》明定截止 12-06）。

    源数据本身截到 12-06，所以这里验证的是**统计口径不会越过截止日**：
    12 月整月的报表只可能包含 1~6 日的数据，任何越过截止日的合计都不合理。
    """
    rep = _month(ctx, "2026-12")
    approved = rep.value("approved_reports")
    assert approved is not None
    # 12 月期内应报 8 条（12-01~12-04 两线；05/06 为免报日）
    assert rep.value("required_days") == 8
    # 应报只有 8 条，所以「已通过」不可能超过它，也就证明没有越界数据混进来
    assert approved <= 8


def test_bad_window_values_rejected(ctx):
    """周期参数格式错误要明确报错，而不是静默算成某个周期。"""
    from reports.period import build_period_report

    with pytest.raises(ValueError):
        build_period_report(ctx, kind="week", period_value="2026-11")  # 月格式塞进周
    with pytest.raises(ValueError):
        build_period_report(ctx, kind="month", period_value="2026-11-30")  # 日塞进月
    with pytest.raises(ValueError):
        build_period_report(ctx, kind="day", period_value="2026-11-30")  # 不支持的周期
    with pytest.raises(ValueError):
        build_period_report(ctx, kind="week", period_value="2026-12-02", line="C")


def test_evidence_attached(ctx):
    """每个数字都要带证据：业务时点、数据版本、源文件。"""
    rep = _week(ctx, "2026-12-02")
    assert rep.as_of == AS_OF
    assert rep.data_version
    srcs = {s.entity for s in rep.metric("planned_qty").evidence.sources}
    assert "产线日报与应报日历" in srcs


def test_rules_cite_kn01(ctx):
    """口径依据必须引用制度条款号（KN-01），不能只写自然语言。"""
    rep = _week(ctx, "2026-12-02")
    assert any("KN-01.1.1" in r for r in rep.rules)
    assert any("KN-01.1.2" in r for r in rep.rules)


# ==========================================================================
# 清洗层单测（不依赖领域包，直接测 SQL 生成）
# ==========================================================================


def test_clean_sql_dedup_after_normalization():
    """去重必须发生在归一之后（否则 `A线` 与 `A` 会被当成两组）。"""
    from data.clean import CleanSpec, build_sql

    spec = CleanSpec.from_yaml(
        {
            "columns": {"line_id": {"cases": {"A线": "A"}}},
            "expr": {"date": {"kind": "date"}},
            "dedupe": {"keys": ["date", "line_id"], "order_by": ["report_id"]},
        }
    )
    sql = build_sql("read_xlsx('x.xlsx', header=true)", spec, columns=["date", "line_id"])

    # REPLACE 段在前，QUALIFY 在最外层
    assert "SELECT * REPLACE" in sql
    assert sql.rstrip().endswith("= 1")
    assert sql.index("QUALIFY") > sql.index("REPLACE")


def test_clean_sql_derives_new_column():
    """派生列（合成主键）不能写进 REPLACE 列表——REPLACE 无法新增列。"""
    from data.clean import CleanSpec, build_sql

    spec = CleanSpec.from_yaml(
        {"expr": {"cal_key": {"kind": "sql", "sql": "\"date\" || '#' || \"line_id\""}}}
    )
    sql = build_sql("read_xlsx('x.xlsx', header=true)", spec, columns=["date", "line_id"])
    assert 'AS "cal_key"' in sql
    assert "REPLACE" not in sql  # 没有要改写的既有列


def test_xlsx_reader_declares_header():
    """读 xlsx 必须显式 header=true，否则表头被当数据、列名退化成 A1。"""
    from pathlib import Path

    from data.engine import DataEngine

    sql = DataEngine._reader_sql("xlsx", Path("a/产线日报与应报日历.xlsx"), "产线日报")
    assert "header=true" in sql
    assert "sheet='产线日报'" in sql
    assert sql.startswith("read_xlsx(")
