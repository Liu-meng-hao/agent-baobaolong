"""P5：报表发布版本——管理者只看正式版，历史版本不随后续数据变化。

验收锚点
--------
1. 主管发布 9/10 的周报 → 管理者看到的是**发布时**的 9/10；
2. 主管之后又审核通过一条（实时 10/10）→ 管理者仍看到 9/10，v1 可回查；
3. 再次发布 → v2；内容完全相同 → 不产生新版本；
4. 未发布 → 管理者得到「暂无正式版」，而不是回落实时数；
5. 发布权限（report.write）只在主管手里。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PACK_DIR = ROOT / "packs" / "wx"
AS_OF = "2026-12-06T23:59:59+08:00"
WEEK = "2026-12-02"
FILL = dict(planned_qty=612, completed_qty=598, inspected_qty=566, qualified_qty=549)


@pytest.fixture()
def world(tmp_path):
    from core.clock import build_clock
    from core.config import Settings
    from core.storage import Storage
    from data.engine import DataEngine
    from data.overlay import attach_daily_overlay
    from data.pack import PackSpec
    from semantic.policy import build_role

    pack = PackSpec.load(PACK_DIR)
    clock = build_clock(AS_OF)
    storage = Storage(Settings(db_path=str(tmp_path / "wx.db")), clock)
    engine = DataEngine(pack)

    def ctx(role: str):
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
            storage=storage,
            clock=clock,
            policy=build_role(pack, role),
        )

    def writer(role: str):
        from services.daily_report import DailyReportWriter

        return DailyReportWriter(storage, clock, build_role(pack, role), engine)

    def publisher(role: str):
        from services.publish import Publisher

        return Publisher(ctx(role))

    yield SimpleNamespace(
        pack=pack,
        clock=clock,
        storage=storage,
        engine=engine,
        ctx=ctx,
        writer=writer,
        publisher=publisher,
        attach=lambda: attach_daily_overlay(engine, storage),
    )
    engine.close()


def prepare_9_of_10(world):
    """补报并审核 12-02 A：此时周报 9/10，源里 12-03 A 仍待审。"""
    line_a = world.writer("line_a")
    line_a.draft(date="2026-12-02", line_id="A", **FILL)
    line_a.submit(date="2026-12-02", line_id="A")
    world.writer("supervisor").approve(date="2026-12-02", line_id="A")
    world.attach()


def test_manager_reads_published_snapshot(world):
    from reports.period import period_key, window_for

    prepare_9_of_10(world)
    key = period_key("week", window_for(world.ctx("supervisor"), "week", WEEK))

    info = world.publisher("supervisor").publish(kind="week", period_value=WEEK)
    assert info["created"] is True and info["version"] == 1
    assert info["period_key"] == key

    # 管理者看到的是发布时的 9/10
    published = world.publisher("manager").read_published(kind="week", period_value=WEEK)
    assert published.value("approved_reports") == 9
    assert published.value("missing_reports") == 0
    assert "正式版 v1" in (published.warnings or [""])[0]

    # 主管之后又审核了源里的 12-03 A → 实时 10/10
    world.writer("supervisor").approve(date="2026-12-03", line_id="A")
    world.attach()
    live = world.publisher("supervisor").view(kind="week", period_value=WEEK)
    assert live.value("approved_reports") == 10

    # 管理者仍看到 9/10：这就是「保留发布时数据」
    still = world.publisher("manager").read_published(kind="week", period_value=WEEK)
    assert still.value("approved_reports") == 9
    assert still.as_of == published.as_of


def test_publish_is_idempotent_and_versioned(world):
    prepare_9_of_10(world)
    boss = world.publisher("supervisor")

    first = boss.publish(kind="week", period_value=WEEK)
    again = boss.publish(kind="week", period_value=WEEK)
    assert first["version"] == 1 and first["created"] is True
    assert again["version"] == 1 and again["created"] is False  # 内容相同不涨版本

    # 数据变化后再发布 → v2，v1 仍是旧的
    world.writer("supervisor").approve(date="2026-12-03", line_id="A")
    world.attach()
    second = boss.publish(kind="week", period_value=WEEK)
    assert second["version"] == 2 and second["created"] is True

    v1 = world.publisher("manager").read_published(kind="week", period_value=WEEK, version=1)
    v2 = world.publisher("manager").read_published(kind="week", period_value=WEEK)
    assert (v1.value("approved_reports"), v2.value("approved_reports")) == (9, 10)
    assert v2.snapshot_id.endswith("v2")


def test_single_line_publish_does_not_override_combined(world):
    """#3 回归：发布键含统计范围——单线发布独立成序列，不顶掉两线合计。"""
    prepare_9_of_10(world)
    boss = world.publisher("supervisor")

    # 两线合计发 v1（键为周期本身，兼容历史）
    combined = boss.publish(kind="week", period_value=WEEK)
    assert combined["version"] == 1 and combined["period_key"] == "2026-W49"

    # A 线单独发：独立序列 v1，键带 :A，而不是把合计顶成 v2
    only_a = boss.publish(kind="week", period_value=WEEK, line="A")
    assert only_a["period_key"] == "2026-W49:A"
    assert only_a["version"] == 1

    # 管理者默认读合计 → 仍是两线合计，不被 A 线顶掉
    latest = world.publisher("manager").read_published(kind="week", period_value=WEEK)
    assert "两线合计" in latest.title
    # A 线正式版独立可读
    a_version = world.publisher("manager").read_published(kind="week", period_value=WEEK, line="A")
    assert "A 线" in a_version.title
    assert a_version.value("approved_reports") <= latest.value("approved_reports")


def test_coverage_identity_with_offday_approved(world):
    """#4 回归：免报日的 approved 日报不计入覆盖，应报=已通过+未过审+未报 恒等。"""
    prepare_9_of_10(world)  # 应报 10、已通过 9、12-03 A 仍 submitted（未过审 1）

    # 往免报日 2026-12-05（周六）的写入层直接插一条 approved
    # （绕开 writer 的应报日校验，专测指标口径）
    with world.storage.connect() as conn:
        conn.execute(
            "INSERT INTO daily_reports (date, line_id, report_id, planned_qty, completed_qty,"
            " inspected_qty, qualified_qty, status, created_at, updated_at)"
            " VALUES ('2026-12-05','A','WX-A-20261205',1,1,1,1,'approved',"
            " '2026-12-05T00:00:00+08:00','2026-12-05T00:00:00+08:00')"
        )
    world.attach()

    rep = world.publisher("supervisor").view(kind="week", period_value=WEEK)
    approved = rep.value("approved_reports")
    required = rep.value("required_days")
    missing = rep.value("missing_reports") or 0
    unapproved = rep.value("unapproved_reports") or 0
    # 免报日那条 approved 不计入：approved 仍是应报日的 9，恒等式成立
    assert approved == 9
    assert approved + unapproved + missing == required


def test_period_report_passes_policy_to_compiler(world, monkeypatch):
    """#7 回归：build_period_report 必须把 ctx.policy 传给 compiler.run。

    不传的话行级过滤（绑线身份的 line_id 收窄）在报表路径不会进 WHERE。
    用 spy 直接断言「policy 被传进去了」，而不是只看结果碰巧对不对。
    """
    from reports.period import build_period_report

    ctx = world.ctx("supervisor")
    seen: dict = {}
    orig = ctx.compiler.run

    def spy(spec, engine, policy=None):
        seen["policy"] = policy
        return orig(spec, engine, policy=policy)

    monkeypatch.setattr(ctx.compiler, "run", spy)
    build_period_report(ctx, kind="week", period_value=WEEK)
    assert seen["policy"] is ctx.policy


def test_empty_period_not_marked_complete(world):
    """#9 回归：无应报项的周期（2026-01）不能被标「数据完整」。"""
    from reports.period import build_period_report

    rep = build_period_report(world.ctx("supervisor"), kind="month", period_value="2026-01")
    flag = next(
        m for sec in rep.sections for m in sec.metrics if m.metric_id == "partial_data"
    )
    assert flag.value == 0.0
    assert "数据完整" not in (flag.note or "")
    assert "无应报项" in (flag.note or "")


def test_empty_period_quantities_are_none_not_zero(world):
    """#5 回归：无数据周期的 SUM 类数量必须是 None（无数据），不能补 0（产量为零）。"""
    from reports.period import build_period_report

    rep = build_period_report(world.ctx("supervisor"), kind="month", period_value="2026-01")
    assert rep.value("planned_qty") is None
    assert rep.value("completed_qty") is None
    # COUNT 类（应报数）无数据是 0（「0 条」是真实语义），与 SUM 类明确区分
    assert rep.value("required_days") == 0


def test_daily_metric_rejects_month_window(world):
    """#6 回归：按日指标配 month 窗口必须在编译期报错，而不是静默返回 0。"""
    import pytest

    from semantic.compiler import CompileError
    from semantic.query import QuerySpec, TimeWindow

    ctx = world.ctx("supervisor")
    spec = QuerySpec(
        metrics=["daily_planned_qty"],  # window=day 的按日指标
        window=TimeWindow(kind="month", as_of=AS_OF, period="2026-11"),
    )
    with pytest.raises(CompileError, match="按日指标"):
        ctx.compiler.compile(spec, policy=ctx.policy)


def test_data_version_includes_overlay(world):
    """#8 回归：补报/审核改的是写入层（源文件不变），data_version 必须随之变化。"""
    engine = world.engine
    v0 = engine.data_version()   # 写入层尚未叠加
    prepare_9_of_10(world)       # 补报 + 审核 12-02 A，并 attach overlay
    v1 = engine.data_version()
    assert v0 != v1

    # 再审核一条 → 写入层内容变 → 版本号再变（缓存失效语义成立）
    world.writer("supervisor").approve(date="2026-12-03", line_id="A")
    world.attach()
    assert engine.data_version() != v1


def test_oa_route_gates_write_operations(world):
    """#10 回归：OA 流程配置真正参与写操作判定（不再是被 COUNT 行数的死数据）。"""
    import pytest

    from semantic.policy import PermissionDenied
    from services.oa_route import actor_role_of, require_route

    supervisor = world.ctx("supervisor").policy
    # 配置内：supervisor 审核日报、发布周报/月报 → 放行
    require_route(world.engine, supervisor, action="approve", object_type="daily")
    require_route(world.engine, supervisor, action="publish", object_type="weekly")
    require_route(world.engine, supervisor, action="publish", object_type="monthly")
    # 配置外：路由表没有 delete → 拒（业务状态保持原样）
    with pytest.raises(PermissionDenied):
        require_route(world.engine, supervisor, action="delete", object_type="daily")
    # 岗位族映射：line_a/line_b → filler；filler 无 approve 路由 → 拒
    assert actor_role_of(world.ctx("line_a").policy) == "filler"
    assert actor_role_of(supervisor) == "supervisor"
    with pytest.raises(PermissionDenied):
        require_route(world.engine, world.ctx("line_a").policy, action="approve", object_type="daily")


def test_unpublished_period_is_explicit(world):
    from services.publish import NotPublished

    manager = world.publisher("manager")
    with pytest.raises(NotPublished, match="还没有正式版"):
        manager.read_published(kind="week", period_value=WEEK)
    with pytest.raises(NotPublished):
        manager.view(kind="week", period_value=WEEK)


def test_publish_permission_is_write_only(world):
    from semantic.policy import PermissionDenied

    for role in ("manager", "line_a"):
        with pytest.raises(PermissionDenied):
            world.publisher(role).publish(kind="week", period_value=WEEK)

    # 发布要留痕：谁在什么时候签发了哪一版
    prepare_9_of_10(world)
    world.publisher("supervisor").publish(kind="week", period_value=WEEK)
    with world.storage.connect() as conn:
        row = conn.execute(
            "SELECT actor, decision FROM audit_log WHERE event = 'report.publish'"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row is not None and row["actor"] == "supervisor" and row["decision"] == "published"


def test_publications_listing(world):
    prepare_9_of_10(world)
    world.publisher("supervisor").publish(kind="week", period_value=WEEK)

    rows = world.publisher("manager").publications(kind="weekly")
    assert len(rows) == 1
    assert rows[0]["version"] == 1 and rows[0]["publisher"] == "supervisor"
    # 列表只给元信息，不把整份报表塞进去
    assert "payload" not in rows[0]
