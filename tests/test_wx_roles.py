"""万新电气 P3：四身份与产线行级权限。

四个演示身份来自《身份切换约定》（packs/wx/data/02_模拟身份）：

    line_a / line_b   filler，绑 A / B 线
    supervisor        看两线 + 审核签发
    manager           只看已发布正式版，原始日报无权限

三条必须守住的契约
-----------------
1. **绑线身份的行过滤在编译期生效**：A 线身份的 SQL 里根本没有 B 线的行，
   不是查出来再靠前端隐藏——换个问法也拿不到。
2. **manager 没有 daily.read**：原始日报在编译期就被否决（docs/11 R6）。
3. **越权请求明确拒答**：line_a 指定 B 线要抛 PermissionDenied，
   不能静默返回空报表（空报表会被误读成「这条线没产量」）。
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


@pytest.fixture(scope="module")
def pack():
    from data.pack import PackSpec

    spec = PackSpec.load(PACK_DIR)
    assert spec.errors == [], f"领域包加载错误：{spec.errors}"
    return spec


@pytest.fixture(scope="module")
def engine(pack):
    from data.engine import DataEngine

    eng = DataEngine(pack)
    yield eng
    eng.close()


@pytest.fixture(scope="module")
def registry(pack):
    from semantic.registry import MetricRegistry

    return MetricRegistry.from_pack(pack)


def _ctx(pack, engine, registry, policy=None):
    from reports.base import ReportContext
    from semantic.compiler import Compiler

    return ReportContext(
        pack=pack,
        registry=registry,
        compiler=Compiler(registry, pack),
        engine=engine,
        as_of=AS_OF,
        stat_date="2026-12-04",
        policy=policy,
    )


def _daily_total(ctx, policy):
    """按身份取当日计划量（日报级指标，scope=daily.read）。"""
    from semantic.query import QuerySpec, TimeWindow

    values, _, _ = ctx.compiler.run(
        QuerySpec(
            metrics=["daily_planned_qty"],
            window=TimeWindow(kind="day", as_of="2026-12-04T23:59:59+08:00"),
        ),
        ctx.engine,
        policy=policy,
    )
    return values[0].value


# ==========================================================================
# 身份声明
# ==========================================================================


def test_four_identities_declared(pack):
    """按《身份切换约定》声明四个身份，产线绑定与岗位权限各就各位。"""
    from semantic.policy import available_roles

    assert dict(available_roles(pack)) == {
        "line_a": "A 线填报员",
        "line_b": "B 线填报员",
        "supervisor": "主管",
        "manager": "管理人员",
    }
    lines = {r.id: r.line for r in pack.roles}
    assert lines == {"line_a": "A", "line_b": "B", "supervisor": None, "manager": None}


def test_guest_has_zero_scopes(pack, engine, registry):
    """未选择身份 = guest：零权限，连报表都看不到。

    HTTP 层在用户没选身份时必须落到 guest，而不是 manager
    （manager 在 wx 包里能读正式报表，等同于未登录访客拿管理权限）。
    """
    from reports.period import build_period_report
    from semantic.policy import GUEST_ROLE_ID, PermissionDenied, build_guest_role

    guest = build_guest_role()
    assert guest.role_id == GUEST_ROLE_ID
    assert guest.scopes == set()
    with pytest.raises(PermissionDenied):
        build_period_report(
            _ctx(pack, engine, registry, guest), kind="week", period_value="2026-12-02"
        )


def test_manager_has_no_daily_read(pack):
    """管理人员回查正式版，原始日报在编译期就否决（docs/11 的关键点）。"""
    from semantic.policy import build_role

    manager = build_role(pack, "manager")
    assert manager.can("report.read")
    assert not manager.can("daily.read")
    assert manager.line is None  # 不绑单线：看的是两线的正式报表


def test_filler_cannot_read_period_report(pack):
    """填报员的权限到日报为止：周报月报由主管发布，不在其可操作范围。

    注：这是**当前 pack.yaml 的显式取舍**（line_a/line_b 只有 daily.*）。
    若 KN-03 要求填报员补报后能回看本期周报，应改包声明而不是改这条测试；
    届时把 report.read 加进 line_a/line_b 的 scopes 即可（行过滤会继续生效）。
    """
    from semantic.policy import build_role

    for rid in ("line_a", "line_b"):
        role = build_role(pack, rid)
        assert role.can("daily.read") and role.can("daily.write")
        assert not role.can("report.read")


# ==========================================================================
# 行级过滤
# ==========================================================================


def test_line_role_gets_row_filter(pack):
    """绑线身份必须带上「只看本线」的编译期过滤。"""
    from semantic.policy import build_role

    a = build_role(pack, "line_a")
    assert a.row_filter == "line_id = $line_id"
    assert a.row_params == {"line_id": "A"}
    assert a.line == "A"

    supervisor = build_role(pack, "supervisor")
    assert supervisor.row_filter is None  # 两线都看，不加行过滤


def test_line_filter_splits_and_sums(pack, engine, registry):
    """A + B 必须等于两线合计：过滤只能少看，不能看错也不能重复。

    不把「12-04 A=500、B=0」当断言：0 与「没有数据」语义不同，
    用 0 证明过滤生效会让后人误以为「B 线没数」也是正常结果。
    这里先证 B 线当日确实有日报（只是计划量为 0），再证两条线相加等于合计。
    """
    from semantic.policy import build_role

    total = _daily_total(_ctx(pack, engine, registry), None)
    a = _daily_total(_ctx(pack, engine, registry, build_role(pack, "line_a")), build_role(pack, "line_a"))
    b = _daily_total(_ctx(pack, engine, registry, build_role(pack, "line_b")), build_role(pack, "line_b"))

    # 事实：12-04 B 线有日报，只是计划量确实为 0（不是缺数据被过滤掉）
    _, rows = engine.query(
        "SELECT report_id, planned_qty FROM mes_产线日报与应报日历"
        " WHERE date = '2026-12-04' AND line_id = 'B'"
    )
    assert rows == [("WX-B-20261204", 0)]

    assert a > 0  # 过滤后 A 线仍能看到自己的数
    assert b == 0
    assert a + b == total


def test_manager_cannot_query_daily_metrics(pack, engine, registry):
    """manager 查日报级指标必须被拒（scope 不匹配），而不是返回全量数据。"""
    from semantic.policy import PermissionDenied, build_role

    with pytest.raises(PermissionDenied):
        _daily_total(_ctx(pack, engine, registry, build_role(pack, "manager")), build_role(pack, "manager"))


# ==========================================================================
# 周期报表的身份约束
# ==========================================================================


def test_period_report_rejects_filler(pack, engine, registry):
    """line_a 调周报要拒答，而不是给一份空报表。"""
    from reports.period import build_period_report
    from semantic.policy import PermissionDenied, build_role

    policy = build_role(pack, "line_a")
    with pytest.raises(PermissionDenied):
        build_period_report(
            _ctx(pack, engine, registry, policy), kind="week", period_value="2026-12-02"
        )


def test_bound_role_cannot_switch_line(pack, engine, registry):
    """绑线身份不能通过参数越权到另一条线。

    这里用 `dataclasses.replace` 造一个「假设 line_a 也有 report.read」的身份，
    而不是往被测对象上 `scopes.add(...)`：改被测对象会让测试互相污染，
    也把「真实身份根本到不了这一步」这个事实藏了起来。
    要验证的是 `_resolve_line` 的产线收敛逻辑，所以显式构造一个够权限的身份。
    """
    from dataclasses import replace

    from reports.period import build_period_report
    from semantic.policy import PermissionDenied, build_role

    bound = build_role(pack, "line_a")
    scoped = replace(bound, scopes=bound.scopes | {"report.read"})
    assert scoped.line == "A" and scoped.can("report.read")
    assert bound.can("report.read") is False  # 真实身份仍然没有报表权限

    with pytest.raises(PermissionDenied) as exc:
        build_period_report(
            _ctx(pack, engine, registry, scoped), kind="week", period_value="2026-12-02", line="B"
        )
    # 产线越权用 target 记具体线，scope 不再被塞成 "line:B" 伪权限
    assert exc.value.target == "B 线（本身份只允许看 A 线）"
    assert ":" not in exc.value.scope


def test_supervisor_sees_both_lines(pack, engine, registry):
    """主管不绑线：两线合计与单线报表都能出，且单线之和等于合计。"""
    from reports.period import build_period_report
    from semantic.policy import build_role

    sup = build_role(pack, "supervisor")
    ctx = _ctx(pack, engine, registry, sup)

    total = build_period_report(ctx, kind="week", period_value="2026-12-02")
    a = build_period_report(ctx, kind="week", period_value="2026-12-02", line="A")
    b = build_period_report(ctx, kind="week", period_value="2026-12-02", line="B")

    assert total.value("planned_qty") == 4865
    assert a.value("planned_qty") + b.value("planned_qty") == 4865
