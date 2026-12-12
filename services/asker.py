"""提问编排：路由 → 快车道 / Agent → 结构化结果。

为什么单独抽一层
----------------
CLI、页面（/ui）、接口（/api）、演示剧本（demo）都要「问一个问题并拿到答案」。
如果各自实现一遍，「三条路径口径一致」就成了口号。

这一层只做编排，不做渲染：谁拿到结果谁自己决定怎么显示。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.logging import get_logger
from graph.router import route
from services.session import Session
from tools.semantic import build_semantic_tools

log = get_logger("services.asker")

# 意图 → (工具名, 参数构造)
FAST_LANE_PLAN = {
    "ops_daily": ("report_ops_daily", lambda p: {"date": p.get("date"), "detail_limit": 10}),
    "approval_daily": (
        "report_approval_daily",
        lambda p: {"date": p.get("date"), "detail_limit": 10},
    ),
    "profit_monthly": ("report_profit_monthly", lambda p: {"period": p.get("period")}),
    "my_todos": ("list_my_todos", lambda p: {}),
    "list_metrics": ("list_metrics", lambda p: {}),
    "period_report": (
        "report_period",
        lambda p: {
            "kind": p.get("kind") or "week",
            "period_value": p.get("period_value"),
            # 产线必须透传：路由已从「A 线/B 线」解析出 line，
            # 这里漏传就会把「A 线周报」答成两线合计。
            "line": p.get("line"),
            "detail_limit": 10,
        },
    ),
}


def _allowed_intents(session: Session) -> set[str] | None:
    """本领域包实际具备的快车道意图；None 表示不限制。"""
    intents = getattr(session.pack, "fast_lane_intents", None)
    return None if intents is None else set(intents)


@dataclass
class Answer:
    question: str
    intent: str
    level: str
    lane: str                      # fastlane | agent | denied | error
    reason: str = ""
    text: str = ""                 # Agent 的自然语言回答
    data: dict[str, Any] | None = None   # 快车道返回的结构化数据（报表/清单）
    tool_calls: list[dict] = field(default_factory=list)
    error: str | None = None
    role: str = ""
    memory_used: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error is None

    def route_dict(self) -> dict[str, str]:
        return {"intent": self.intent, "level": self.level, "reason": self.reason}


def answer_question(
    session: Session,
    question: str,
    *,
    with_agent: bool = True,
    with_skills: bool = True,
    with_memory: bool = True,
    user_id: str = "",
    history: list[dict[str, str]] | None = None,
) -> Answer:
    """回答一个问题。快车道优先；未命中则交 Agent。

    `history` 是此前的对话轮次（`[{"role": "user"|"assistant", "content": ...}]`），
    只用于让 Agent 理解指代（「那 B 线呢」「为什么」），**不作为数字依据**——
    提示词里已明确要求任何数值都重新取数。快车道是确定性的，不需要历史。
    """
    from semantic.policy import PermissionDenied

    ctx = session.ctx
    policy = session.policy
    decision = route(
        question, ctx.as_of, allowed_intents=_allowed_intents(session)
    )

    base = Answer(
        question=question,
        intent=decision.intent,
        level=decision.level,
        lane="fastlane" if decision.is_fast_lane else "agent",
        reason=decision.reason,
        role=policy.role_id,
    )

    if ctx.storage is not None:
        ctx.storage.log_route(
            raw_input=question,
            intent=decision.intent,
            level=decision.level,
            confidence=None,
        )

    tools = {t.name: t for t in build_semantic_tools(ctx, policy)}

    try:
        # ---------- 快车道 ----------
        if decision.is_fast_lane:
            plan = FAST_LANE_PLAN.get(decision.intent)
            if plan is None:
                base.lane = "error"
                base.error = "该问题不在快车道范围内"
                return base

            name, args_fn = plan
            if name not in tools:
                from tools.semantic import TOOL_SCOPES
                from tools.semantic import _allowed as scope_allows

                if not scope_allows(name, policy):
                    # 工具存在但被角色裁剪 → 这是越权，不是「需要 Agent」
                    raise PermissionDenied(TOOL_SCOPES.get(name) or "unknown", policy.role_id)

                # 本包根本没有这个工具（例如万新包没有待办）：降级给 Agent，
                # 让它如实说明「当前场景不具备该能力」，而不是报成越权。
                base.reason = f"{base.reason}；本包无该工具，降级 Agent"
            else:
                result = tools[name].invoke(args_fn(decision.params))
                if isinstance(result, dict) and result.get("error"):
                    # 「还没有正式版」是业务状态，不是故障：管理人员本来就只读已签发版本。
                    # 按错误抛出会让页面/接口把它渲染成失败（422 / 红字），
                    # 而正确答案恰恰是「暂无正式版，请主管先发布」。
                    if result.get("kind") == "not_published":
                        base.text = str(result["error"])
                        _audit(
                            ctx,
                            "ask.fastlane",
                            policy,
                            "not_published",
                            {"intent": decision.intent},
                        )
                        return base

                    base.lane = "error"
                    base.error = str(result["error"])
                    return base

                base.data = result if isinstance(result, dict) else {"items": result}
                base.text = _fast_lane_text(decision.intent, base.data)
                _audit(ctx, "ask.fastlane", policy, "ok", {"intent": decision.intent})
                return base

        # ---------- Agent ----------
        if not with_agent:
            base.lane = "error"
            base.error = "未启用 Agent，且该问题不在快车道范围内"
            return base

        from graph.agent import ask as agent_ask
        from graph.agent import build_context_block
        from tools.skills import build_skill_tools

        agent_tools = list(tools.values())
        prompts: list[str] = []

        # 记忆注入：只注入偏好/别名/经验，**绝不注入数值**
        if with_memory and session.memory is not None and user_id:
            try:
                inj = session.memory.build_injection(
                    user_id, allowed_scopes=set(policy.scopes)
                )
                if inj.text:
                    prompts.append(inj.text)
                    base.memory_used = [e.to_dict() for e in inj.entries]
            except Exception as exc:  # noqa: BLE001 - 记忆坏了不该拖垮问答
                log.warning("memory.inject.failed", error=str(exc))

        if with_skills:
            from skills.registry import load_skills

            try:
                registry = load_skills(session.pack.dir)
                agent_tools = agent_tools + build_skill_tools(registry)
                prompts.append(registry.prompt_block())
            except Exception as exc:  # noqa: BLE001 - 技能坏了不该拖垮问答
                log.warning("skills.load.failed", error=str(exc))

        # 记忆类工具：只给「记偏好/记别名/写经验草稿/提议改口径」，
        # 没有「写入数值」这类工具——铁律在工具集层面就堵住了
        if with_memory and session.memory is not None and user_id:
            from tools.memory_tools import build_memory_tools

            try:
                agent_tools = agent_tools + build_memory_tools(
                    session.memory, session.proposals, ctx.registry, user_id, policy
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("memory.tools.failed", error=str(exc))

        skill_prompt = "\n\n".join(p for p in prompts if p)
        # 企业名 / 身份 / 业务时点 / 真实工具清单：每轮从运行时注入，
        # 不写死在提示词里——写死就必然与换包后的实际工具对不上。
        context_block = build_context_block(session.pack, policy, ctx.as_of, agent_tools)
        result = agent_ask(
            question,
            agent_tools,
            policy=policy,
            skill_prompt=skill_prompt,
            context_block=context_block,
            history=history,
        )
        base.text = result.text
        base.tool_calls = result.tool_calls
        base.lane = "agent"
        _audit(
            ctx,
            "ask.agent",
            policy,
            "ok",
            {"question": question, "tools": len(agent_tools), "calls": len(result.tool_calls)},
        )
        return base

    except PermissionDenied as exc:
        base.lane = "denied"
        base.error = f"当前角色无权查看该数据（{exc.scope}）"
        _audit(
            ctx,
            "permission.denied",
            policy,
            "denied",
            {"scope": exc.scope, "question": question},
        )
        return base


def _fast_lane_text(intent: str, data: dict[str, Any]) -> str:
    """给快车道结果补一句人读摘要（页面直接用）。"""
    if intent in {"ops_daily", "approval_daily", "profit_monthly", "period_report"}:
        return str(data.get("title") or "")
    if intent == "my_todos":
        items = data.get("items", [])
        return f"你名下共 {len(items)} 条待办"
    if intent == "list_metrics":
        return f"可用指标 {len(data)} 个"
    return ""


def _audit(ctx, event: str, policy, decision: str, detail: dict) -> None:
    if ctx.storage is None:
        return
    ctx.storage.log_audit(
        event,
        actor=policy.role_id,
        role=policy.role_id,
        decision=decision,
        detail=detail,
    )