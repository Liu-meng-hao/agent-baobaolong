"""P4：日报状态机（补报 / 提交 / 审核 / 退回）与报表叠加。

验收锚点（docs/12 §5 / 题面第 4 条）
----------------------------------
* `2026-12-02 A` 是缺报项 → 补报并审核后，统一周报 已通过 8/10 → **9/10**，
  未报 1 → 0；
* `2026-12-03 A` 是源里的 submitted → 主管审核后 未过审 1 → 0；
* 草稿与待审**不进实绩**（KN-01 §1.3）。

这些用例全部用临时库（tmp_path），不碰 `var/agent.db`、不改素材文件。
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
WEEK_ANCHOR = "2026-12-02"

#: 12-02 A 的补报数量（测试固定值，报表合计据此复算）
FILL = dict(planned_qty=612, completed_qty=598, inspected_qty=566, qualified_qty=549)


# --------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------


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

    def writer(role: str):
        from services.daily_report import DailyReportWriter

        return DailyReportWriter(storage, clock, build_role(pack, role), engine)

    yield SimpleNamespace(
        pack=pack,
        clock=clock,
        storage=storage,
        engine=engine,
        writer=writer,
        attach=lambda: attach_daily_overlay(engine, storage),
    )
    engine.close()


def weekly(world, line: str | None = None):
    from reports.base import ReportContext
    from reports.period import build_period_report
    from semantic.compiler import Compiler
    from semantic.registry import MetricRegistry

    # 每次出报表前重新叠加：生产路径里每个请求都会开新会话，
    # 写入层变了报表就该跟着变；测试里手动模拟这一步。
    world.attach()
    registry = MetricRegistry.from_pack(world.pack)
    ctx = ReportContext(
        pack=world.pack,
        registry=registry,
        compiler=Compiler(registry, world.pack),
        engine=world.engine,
        as_of=AS_OF,
        stat_date="2026-12-06",
        storage=world.storage,
        clock=world.clock,
        policy=world.writer("manager").policy,
    )
    return build_period_report(
        ctx, kind="week", period_value=WEEK_ANCHOR, line=line, detail_limit=50
    )


# ==========================================================================
# 状态机主链路
# ==========================================================================


def test_supplement_unapproved_does_not_enter_actuals(world):
    """草稿 / 待审都不落实绩：已通过仍是 8，未报变 0、未过审变 2。"""
    w = world.writer("line_a")
    draft = w.draft(date="2026-12-02", line_id="A", **FILL)
    assert draft.status == "draft"
    assert draft.report_id == "WX-A-20261202"

    world.attach()
    rep = weekly(world)
    assert rep.value("approved_reports") == 8  # 草稿不落实绩
    assert rep.value("missing_reports") == 1  # 草稿算未报
    assert rep.value("unapproved_reports") == 1

    w.submit(date="2026-12-02", line_id="A")
    rep = weekly(world)
    assert rep.value("approved_reports") == 8
    assert rep.value("missing_reports") == 0  # 已提交 → 不再算未报
    assert rep.value("unapproved_reports") == 2  # 12-02 A + 12-03 A
    assert rep.value("partial_data") == 1.0


def test_supplement_and_approval_reach_weekly_9_of_10(world):
    """补报 12-02 A → 9/10；再审核源里的 12-03 A → 10/10（完整周）。"""
    line_a = world.writer("line_a")
    line_a.draft(date="2026-12-02", line_id="A", **FILL)
    line_a.submit(date="2026-12-02", line_id="A")

    boss = world.writer("supervisor")
    receipt = boss.approve(date="2026-12-02", line_id="A")
    assert receipt.changed is True and receipt.status == "approved"

    # 第一步：只补报 12-02 A → 9/10，未报 0，未过审 1（源里 12-03 A 仍是 submitted）
    rep = weekly(world)
    assert rep.value("approved_reports") == 9
    assert rep.value("required_days") == 10
    assert rep.value("missing_reports") == 0
    assert rep.value("unapproved_reports") == 1
    assert rep.value("partial_data") == 1.0
    assert rep.value("planned_qty") == 4865 + FILL["planned_qty"]

    # 源数据里 2026-12-03 A 是 submitted：审核它需要先抄进写入层
    seeded = boss.approve(date="2026-12-03", line_id="A")
    assert seeded.changed is True
    assert seeded.report_id == "WX-A-20261203"  # 沿用源编号
    assert seeded.status == "approved"

    # 第二步：两条都通过 → 10/10，完整周
    rep = weekly(world)
    assert rep.value("approved_reports") == 10
    assert rep.value("missing_reports") == 0
    assert rep.value("unapproved_reports") == 0
    assert rep.value("partial_data") == 0.0

    # 实绩 = 原 8 条 + 补报 + 12-03 A（源里已存在但未过审的那条）
    assert rep.value("planned_qty") == 4865 + FILL["planned_qty"] + 616
    assert rep.value("completed_qty") == 4719 + FILL["completed_qty"] + 644
    assert rep.value("inspected_qty") == 4568 + FILL["inspected_qty"] + 636
    assert rep.value("qualified_qty") == 4480 + FILL["qualified_qty"] + 630

    tags = {(r["date"], r["line_id"], r["tag"]) for r in rep.rows}
    assert ("2026-12-02", "A", "未报") not in tags
    assert ("2026-12-03", "A", "未通过审核") not in tags


def test_overlay_covers_business_key_without_duplicating(world):
    """叠加按 (date, line_id) 整键覆盖：行数只增加真正的新补报。"""
    before = world.engine.count("mes_产线日报与应报日历")
    boss = world.writer("supervisor")

    # 只审核源里已有的 12-03 A：不应新增行
    boss.approve(date="2026-12-03", line_id="A")
    world.attach()
    assert world.engine.count("mes_产线日报与应报日历") == before

    _, rows = world.engine.query(
        "SELECT status FROM mes_产线日报与应报日历"
        " WHERE date = '2026-12-03' AND line_id = 'A'"
    )
    assert rows == [("approved",)]  # 同键仍只有一条

    # 补报 12-02 A：新增一条
    line_a = world.writer("line_a")
    line_a.draft(date="2026-12-02", line_id="A", **FILL)
    line_a.submit(date="2026-12-02", line_id="A")
    boss.approve(date="2026-12-02", line_id="A")
    from data.overlay import attach_daily_overlay

    attach_daily_overlay(world.engine, world.storage)  # 重复叠加也必须幂等
    assert world.engine.count("mes_产线日报与应报日历") == before + 1


def test_return_then_revise_and_resubmit(world):
    """退回 → 修改（沿用 report_id）→ 重新提交 → 审核通过。"""
    line_a = world.writer("line_a")
    boss = world.writer("supervisor")

    draft = line_a.draft(date="2026-12-02", line_id="A", **FILL)
    line_a.submit(date="2026-12-02", line_id="A")

    returned = boss.return_back(
        date="2026-12-02", line_id="A", reason="完工量与排产单不符，请复核"
    )
    assert returned.status == "returned"
    assert returned.record["audit_note"] == "完工量与排产单不符，请复核"

    world.attach()
    rep = weekly(world)
    assert rep.value("missing_reports") == 0
    assert rep.value("unapproved_reports") == 2  # 退回待改 + 源里待审

    revised = line_a.revise(
        date="2026-12-02",
        line_id="A",
        planned_qty=612,
        completed_qty=590,
        inspected_qty=566,
        qualified_qty=549,
        note="按排产单复核后调整完工量",
    )
    assert revised.report_id == draft.report_id  # 退回不换号
    assert revised.status == "returned"  # 修改不等于提交

    line_a.submit(date="2026-12-02", line_id="A")
    boss.approve(date="2026-12-02", line_id="A")

    world.attach()
    rep = weekly(world)
    assert rep.value("approved_reports") == 9
    assert rep.value("planned_qty") == 4865 + 612


# ==========================================================================
# 校验与权限
# ==========================================================================


def test_draft_rejects_missing_and_inconsistent_quantities(world):
    """缺必填/负数量/量纲倒挂一律拒收：不写 0 占位。"""
    w = world.writer("line_a")

    with pytest.raises(ValueError, match="缺必填"):
        w.draft(date="2026-12-02", line_id="A", planned_qty=1, completed_qty=None,
                inspected_qty=1, qualified_qty=1)

    with pytest.raises(ValueError, match="不能为负数"):
        w.draft(date="2026-12-02", line_id="A", planned_qty=-1, completed_qty=10,
                inspected_qty=9, qualified_qty=8)

    with pytest.raises(ValueError, match="合格量"):
        w.draft(date="2026-12-02", line_id="A", planned_qty=100, completed_qty=90,
                inspected_qty=80, qualified_qty=81)

    with pytest.raises(ValueError, match="检验量"):
        w.draft(date="2026-12-02", line_id="A", planned_qty=100, completed_qty=90,
                inspected_qty=95, qualified_qty=90)

    # 拒收之后写入层必须是空的，不能留下半条记录
    assert world.storage.list_daily_reports() == []


def test_draft_rejects_wrong_day(world):
    """未来日期、免报日、已审核/已待审的日期都不能补报。"""
    w = world.writer("line_a")

    with pytest.raises(ValueError, match="未来"):
        w.draft(date="2026-12-07", line_id="A", **FILL)

    with pytest.raises(ValueError, match="免报日"):
        w.draft(date="2026-12-05", line_id="A", **FILL)

    with pytest.raises(ValueError, match="已审核通过"):
        w.draft(date="2026-12-01", line_id="A", **FILL)  # 源里已是 approved

    with pytest.raises(ValueError, match="已有待审日报"):
        w.draft(date="2026-12-03", line_id="A", **FILL)  # 源里是 submitted

    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        w.draft(date="2026/12/02", line_id="A", **FILL)


def test_line_scope_is_enforced(world):
    """填报员只能动本线；跨线明确拒答，不静默改成本线。"""
    from semantic.policy import PermissionDenied

    line_a = world.writer("line_a")
    with pytest.raises(PermissionDenied):
        line_a.draft(date="2026-12-02", line_id="B", **FILL)
    with pytest.raises(PermissionDenied):
        line_a.get(date="2026-12-02", line_id="B")

    line_b = world.writer("line_b")
    with pytest.raises(PermissionDenied):
        line_b.submit(date="2026-12-02", line_id="A")

    # 填报员没有 audit 权限：不能审自己的报表
    line_a.draft(date="2026-12-02", line_id="A", **FILL)
    line_a.submit(date="2026-12-02", line_id="A")
    with pytest.raises(PermissionDenied):
        line_a.approve(date="2026-12-02", line_id="A")
    with pytest.raises(PermissionDenied):
        line_a.return_back(date="2026-12-02", line_id="A", reason="x")


def test_line_cross_attempt_is_audited(world):
    """跨线越权必须留痕（R6）：演示时要能查到「拦截发生过」。"""
    from semantic.policy import PermissionDenied

    line_a = world.writer("line_a")
    with pytest.raises(PermissionDenied):
        line_a.draft(date="2026-12-02", line_id="B", **FILL)

    with world.storage.connect() as conn:
        row = conn.execute(
            "SELECT role, decision, detail FROM audit_log"
            " WHERE event = 'permission.denied' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row is not None, "越权没有留痕"
    assert row["role"] == "line_a"
    assert row["decision"] == "denied"
    assert '"target": "B"' in row["detail"]


def test_manager_cannot_read_raw_daily(world):
    """管理者连日报都读不到（pack 里 manager 无 daily.read）。"""
    from semantic.policy import PermissionDenied

    manager = world.writer("manager")
    with pytest.raises(PermissionDenied):
        manager.get(date="2026-12-02", line_id="A")
    with pytest.raises(PermissionDenied):
        manager.list_mine()


def test_illegal_transitions_rejected(world):
    """未提交不能审核；已通过不能退回/再提交；退回必须写理由。"""
    line_a = world.writer("line_a")
    boss = world.writer("supervisor")

    line_a.draft(date="2026-12-02", line_id="A", **FILL)
    with pytest.raises(ValueError, match="只有「待审核」可以审核通过"):
        boss.approve(date="2026-12-02", line_id="A")

    line_a.submit(date="2026-12-02", line_id="A")
    with pytest.raises(ValueError, match="退回必须填写理由"):
        boss.return_back(date="2026-12-02", line_id="A", reason="  ")

    boss.approve(date="2026-12-02", line_id="A")
    with pytest.raises(ValueError, match="不能退回"):
        boss.return_back(date="2026-12-02", line_id="A", reason="晚了")
    with pytest.raises(ValueError, match="不能再提交"):
        line_a.submit(date="2026-12-02", line_id="A")

    with pytest.raises(ValueError, match="没有可审核的日报"):
        boss.approve(date="2026-11-15", line_id="A")


def test_actions_are_idempotent(world):
    """重复提交/审核不报错、不重复落库（与 OA 待办的幂等约定一致）。"""
    line_a = world.writer("line_a")
    boss = world.writer("supervisor")

    line_a.draft(date="2026-12-02", line_id="A", **FILL)
    first = line_a.submit(date="2026-12-02", line_id="A")
    second = line_a.submit(date="2026-12-02", line_id="A")
    assert (first.changed, second.changed) == (True, False)

    ok = boss.approve(date="2026-12-02", line_id="A")
    again = boss.approve(date="2026-12-02", line_id="A")
    assert (ok.changed, again.changed) == (True, False)
    assert ok.report_id == again.report_id

    # 源里已通过的日期重复审核也只是「无变化」
    assert boss.approve(date="2026-12-01", line_id="A").changed is False

    assert len(world.storage.list_daily_reports()) == 1


def test_audit_trail_written(world):
    """每个状态迁移都要留痕：audit_log 里能查到动作、角色、前后状态。"""
    line_a = world.writer("line_a")
    boss = world.writer("supervisor")
    line_a.draft(date="2026-12-02", line_id="A", **FILL)
    line_a.submit(date="2026-12-02", line_id="A")
    boss.approve(date="2026-12-02", line_id="A")

    with world.storage.connect() as conn:
        rows = conn.execute(
            "SELECT event, actor, role, decision, detail FROM audit_log"
            " WHERE event LIKE 'daily.%' ORDER BY id"
        ).fetchall()
    events = [r["event"] for r in rows]
    assert events == ["daily.draft", "daily.submit", "daily.approve"]
    assert rows[0]["role"] == "line_a"
    assert rows[-1]["role"] == "supervisor"
    assert '"to": "approved"' in rows[-1]["detail"]


def test_source_file_is_untouched(world):
    """补报/审核只写写入层，素材文件字节不变。"""
    from data.engine import file_digest

    view = "mes_产线日报与应报日历"
    before = file_digest(world.engine.file_of(view))

    line_a = world.writer("line_a")
    line_a.draft(date="2026-12-02", line_id="A", **FILL)
    line_a.submit(date="2026-12-02", line_id="A")
    world.writer("supervisor").approve(date="2026-12-02", line_id="A")
    world.attach()

    assert file_digest(world.engine.file_of(view)) == before


def test_empty_write_layer_keeps_baseline(world):
    """写入层为空时叠加是空操作：基线 8/10 与 260 行完全不变。"""
    from data.overlay import attach_daily_overlay

    assert attach_daily_overlay(world.engine, world.storage) == 0
    assert world.engine.count("mes_产线日报与应报日历") == 260
    rep = weekly(world)
    assert rep.value("approved_reports") == 8
    assert rep.value("missing_reports") == 1
    assert rep.value("unapproved_reports") == 1
