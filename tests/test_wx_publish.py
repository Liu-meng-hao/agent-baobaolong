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
