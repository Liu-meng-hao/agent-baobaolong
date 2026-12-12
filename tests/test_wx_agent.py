"""万新电气：Agent 外壳的「时效性」与「能力边界」。

这三条是录屏里最容易翻车的地方，且都不是业务口径问题，而是**上下文问题**：

1. **业务时点进不去模型的脑子**
   此前提示词写死「系统已给定业务时点」，而 `build_agent` 从没传过时点，
   于是「12 月 2 日 A 线补报」被反问「2024 还是 2025」，模型只调了 `list_skills`。
   现在由 `build_context_block()` 每轮注入企业名 / 身份 / 业务时点 / 真实工具清单。

2. **提示词里的企业名与工具清单是默认包的**
   换到万新包后，提示词仍自称「豫北筛分设备」并列出 ops/approval/profit 三张报表，
   而这三张表在万新包里一个都没有。现在清单由实际装配的工具生成。

3. **「本包没这个能力」被误报成「你越权」**
   万新包没有待办工具，问「我的待办」曾直接回「无权查看 todo.read.self」。
   现在快车道按包声明的 `agent.intents` 过滤，未命中就降级交 Agent 如实说明。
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


def _ctx(pack, engine, registry, policy=None, *, with_storage: bool = False):
    from reports.base import ReportContext
    from semantic.compiler import Compiler

    return ReportContext(
        pack=pack,
        registry=registry,
        compiler=Compiler(registry, pack),
        engine=engine,
        as_of=AS_OF,
        stat_date="2026-12-06",
        # 主管路径（实时算）不碰存储；这里给一个占位对象只为通过工具的装配守卫，
        # 需要读正式版（管理者路径）的用例不在本文件里。
        storage=object() if with_storage else None,
        clock=object() if with_storage else None,
        policy=policy,
    )


# ==========================================================================
# 上下文注入
# ==========================================================================


def test_context_block_carries_pack_identity_and_time(pack):
    """企业名、身份、业务时点必须来自运行时，而不是提示词里写死。"""
    from graph.agent import build_context_block
    from semantic.policy import build_role

    policy = build_role(pack, "line_a")
    block = build_context_block(pack, policy, AS_OF, [])

    assert "万新电气" in block
    assert "豫北" not in block  # 默认包的企业名不得串味
    assert "A 线填报员" in block and "line_a" in block
    assert "2026-12-06" in block
    # 绑线身份必须在上下文里就说清范围，而不是等模型自己想起来
    assert "只允许 A 线" in block


def test_context_block_lists_real_tools_only(pack, engine, registry):
    """清单必须等于本轮真实装配结果：模型只能调清单里的工具。"""
    from graph.agent import build_context_block
    from semantic.policy import build_role
    from tools.semantic import build_semantic_tools, tool_names

    policy = build_role(pack, "supervisor")
    tools = build_semantic_tools(
        _ctx(pack, engine, registry, policy, with_storage=True), policy
    )
    names = tool_names(tools)
    block = build_context_block(pack, policy, AS_OF, tools)

    for name in names:
        assert f"`{name}`" in block, f"工具 {name} 没进上下文清单"

    # 万新包没有这三张默认包报表；清单里出现它们，模型就会去调不存在的工具
    for ghost in ("report_ops_daily", "report_profit_monthly", "list_my_todos"):
        assert f"`{ghost}`" not in block

    # 有 daily 写工具时，必须给出「只起草、不提交」的动作规则
    assert "daily_draft_report" in block and "只起草" in block


def test_subagents_inherit_context_block(pack, engine, registry):
    """问题被分派给子 Agent 时，时点与产线范围不能丢——真正取数的是它。"""
    from graph.agent import build_context_block, build_subagents
    from semantic.policy import build_role
    from tools.semantic import build_semantic_tools

    policy = build_role(pack, "supervisor")
    tools = build_semantic_tools(_ctx(pack, engine, registry, policy), policy)
    block = build_context_block(pack, policy, AS_OF, tools)

    subs = build_subagents(tools, context_block=block)
    assert subs, "主管应当有可用的子 Agent"
    for sub in subs:
        assert "2026-12-06" in sub["prompt"]
        assert "万新电气" in sub["prompt"]


# ==========================================================================
# 工具集：周期报表按身份裁剪
# ==========================================================================


def test_period_report_tool_available_to_reviewers(pack, engine, registry):
    from semantic.policy import build_role
    from tools.semantic import build_semantic_tools, tool_names

    for rid in ("supervisor", "manager"):
        policy = build_role(pack, rid)
        names = tool_names(build_semantic_tools(_ctx(pack, engine, registry, policy), policy))
        assert "report_period" in names, f"{rid} 应当能出周报/月报"


def test_period_report_tool_hidden_from_filler(pack, engine, registry):
    """填报员没有 report.read：工具在装配层就不出现，而不是靠提示词拒绝。"""
    from semantic.policy import build_role
    from tools.semantic import build_semantic_tools, tool_names

    for rid in ("line_a", "line_b"):
        policy = build_role(pack, rid)
        names = tool_names(build_semantic_tools(_ctx(pack, engine, registry, policy), policy))
        assert "report_period" not in names


def test_period_report_tool_returns_weekly_numbers(pack, engine, registry):
    """工具层的周报数字必须与报表层一致（主管看实时数，可据此签发）。"""
    from semantic.policy import build_role
    from tools.semantic import build_semantic_tools

    policy = build_role(pack, "supervisor")
    ctx = _ctx(pack, engine, registry, policy, with_storage=True)
    tools = {t.name: t for t in build_semantic_tools(ctx, policy)}

    data = tools["report_period"].invoke(
        {"kind": "week", "period_value": "2026-12-06"}
    )
    assert "error" not in data, data
    assert "周报" in data["title"]
    values = {
        m["metric_id"]: m["value"]
        for sec in data["sections"]
        for m in sec["metrics"]
    }
    assert values["planned_qty"] == 4865
    # detail_limit=0：不要明细就不该返回明细，避免把整张日历塞进上下文
    assert data["rows"] == []


# ==========================================================================
# 快车道能力边界
# ==========================================================================


def test_route_downgrades_when_pack_lacks_tool(pack):
    """「我的待办」在万新包里没有对应工具 → 交 Agent，而不是报越权。"""
    from graph.router import route

    allowed = set(pack.fast_lane_intents or [])
    decision = route("我的待办有哪些", AS_OF, allowed_intents=allowed)

    assert decision.level == "L3"
    assert decision.intent == "agent"
    assert "没有该能力" in decision.reason


def test_route_keeps_supported_intent(pack):
    """包内确实有的动作仍走快车道，且槽位解析到业务时点所在周。"""
    from graph.router import route

    allowed = set(pack.fast_lane_intents or [])
    decision = route("上周的统一周报，计划完成率和检验合格率是多少？", AS_OF,
                     allowed_intents=allowed)

    assert decision.intent == "period_report"
    assert decision.is_fast_lane
    assert decision.params["kind"] == "week"
    assert decision.params["period_value"] == "2026-12-06"


def test_pack_declares_only_available_intents(pack):
    """快车道白名单不能声明包里没有的工具，否则会在运行时撞空。"""
    assert pack.fast_lane_intents is not None
    assert set(pack.fast_lane_intents) <= {"period_report", "list_metrics"}


# ==========================================================================
# 技能与能力清单
# ==========================================================================


def test_wx_skill_loadable_and_tools_exist(pack, engine, registry):
    """技能里让模型调的工具必须真的存在。

    技能正文是「怎么回答」，写错一个工具名模型就会去调一个空名字，
    然后编一个数字出来——这是技能最危险的失效方式，所以在此钉死。
    """
    from semantic.policy import build_role
    from skills.registry import load_skills
    from tools.semantic import build_semantic_tools, tool_names

    reg = load_skills(pack.dir)
    assert reg.errors == []
    assert "period_report_review" in reg.names

    policy = build_role(pack, "supervisor")
    names = set(tool_names(build_semantic_tools(_ctx(pack, engine, registry, policy), policy)))

    meta = reg.load("period_report_review")
    assert meta.description and "周报" in meta.description
    assert set(meta.allowed_tools) <= names, set(meta.allowed_tools) - names


# ==========================================================================
# 记忆链路可达（此前 user_id 从未传过，等于写了没用）
# ==========================================================================


def _session(tmp_path):
    from core.clock import build_clock
    from core.config import Settings
    from data.pack import PackSpec
    from services.session import open_session

    pack = PackSpec.load(PACK_DIR)
    settings = Settings(pack="wx", db_path=str(tmp_path / "wx.db"), business_now=AS_OF)
    return open_session(
        role_id="manager", settings=settings, clock=build_clock(AS_OF), pack=pack
    )


def test_memory_tools_reachable_only_with_user_id(monkeypatch, tmp_path):
    """传了 user_id 才装配记忆工具：这是「记忆链路通不通」的最小证据。"""
    from graph import agent as agent_mod

    seen: list[set[str]] = []

    def fake_ask(question, tools, **kwargs):
        seen.append({t.name for t in tools})
        return agent_mod.AgentAnswer(text="ok")

    monkeypatch.setattr(agent_mod, "ask", fake_ask)

    session = _session(tmp_path)
    try:
        from services.asker import answer_question

        answer_question(session, "为什么上周的周报缺了两条", user_id="manager")
        answer_question(session, "为什么上周的周报缺了两条", user_id="")
    finally:
        session.close()

    assert "remember_preference" in seen[0], "传了 user_id 却没装配记忆工具"
    assert "remember_preference" not in seen[1], "没传 user_id 却装配了记忆工具"


# ==========================================================================
# 「暂无正式版」是业务状态，不是故障
# ==========================================================================


def test_manager_unpublished_period_is_not_an_error(tmp_path):
    """管理人员查未发布周报：应得到一句说明，而不是 lane=error / 422。"""
    from services.asker import answer_question

    session = _session(tmp_path)
    try:
        ans = answer_question(
            session, "上周的统一周报，计划完成率和检验合格率是多少？", with_agent=False
        )
    finally:
        session.close()

    assert ans.ok, ans.error
    assert ans.lane == "fastlane"
    assert "正式版" in ans.text
