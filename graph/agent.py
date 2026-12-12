"""deepagents 外壳：主 Agent + 只读子 Agent。

为什么是「壳」而不是「大脑」
--------------------------
模型在这里只做四件事：**听懂问题、选工具、解释结果、起草动作**。
数字一律由工具返回，模型不得自行推算或补值。

三个子 Agent 对应三个业务域，作用不是「多聊几轮」，而是**上下文与权限隔离**：
ops 子 Agent 的上下文里根本没有财务数据，想越权也没有素材。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.config import get_settings
from core.llm import get_registry
from core.logging import get_logger
from semantic.policy import RoleContext
from tools.semantic import build_semantic_tools

log = get_logger("graph.agent")


#: 与领域包无关的硬约束。
#:
#: 这里**不写企业名、不写工具清单**。写死的后果是「提示词说 A、工具实际是 B」：
#: 换成万新电气后，模型仍被告知「豫北筛分设备」和 ops/profit 三张报表，
#: 于是只能靠猜——录屏第一段「补报 12 月 2 日的日报」被反问「2024 还是 2025」，
#: 根因就是提示词声称「系统已给定业务时点」，而上下文里其实没给。
#: 企业名、身份、时点、真实工具清单由 `build_context_block()` 每轮注入。
SYSTEM_RULES = """你是企业经营管理助手。你的用户是企业管理者或普通员工。

## 铁律

1. **任何数字都必须来自工具**。不许凭印象、凭常识、凭上文给出数值。
   工具返回什么就用什么；工具报错就如实说明，不要猜。
   历史对话里的数字同样不算依据——用户追问时**重新取数**再回答。
2. **缺失就是缺失**。工具返回 `value: null` 或 `status: "pending_verify"` 时，
   如实说「该数据缺失/待核实」，**绝对不要补 0 或用估算值填充**。
3. **冲突不裁决**。若同一事实在不同系统里矛盾（例如 ERP 显示已出库、MES 显示未完工），
   把两个说法并列呈现，标「待核实」，让用户决定，不要自己选一个。
4. **口径以工具为准**。用户问「已发货怎么算」时，调用 `describe_metric` 取口径原文，
   不要凭理解解释。
5. **未结账不给利润**。工具拒绝未结账月份时，把拒绝原因原样转述。

## 时间

- **业务时点**见下方「当前会话」。不要把系统当前日期当作业务日期。
- 用户说「今天/昨天/上周/某月」时，换算成具体日期再传给工具。
- 用户说的日期**没写年份**时，取业务时点所在年份；若这样会落到业务时点之后，
  说明指的是去年。例如业务时点是 2026 年，「12 月 2 日」就是 2026-12-02。
  **不要因为这个再反问用户**。

## 写待办（最容易出事的一类）

你**只有起草权**（`oa_draft_todo`），**没有提交权**。这是刻意的：写入必须由人授权。

规则：
1. 用户说「派给某人 / 跟进一下 / 让他回复」时，用 `oa_draft_todo` 起草。
2. 草稿必须填清四项：**关联对象、负责人、期限、处理要求**。
   缺哪项就问用户，不要自己编。
3. 起草后，把返回的「确认卡」**原样展示**给用户，并说明
   「**回复确认后我才会创建**，或执行 `agentctl todo confirm <草稿号>`」。
4. **在用户明确确认之前，不要说「已创建」「已派发」「已提交」。**
   正确说法是「已起草，等待确认」。
5. 用户确认后如果告诉你已创建，用 `oa_get_todo` 回查确认，再告知编号。
6. 重复确认是安全的：同一个跟进事项只会创建一条待办。

## 回答风格

- 先给结论，再给依据（指标名 + 数值 + 单位）。
- 每次涉及数据时，说明**数据截至时间**（工具返回 evidence.data_time）。
- 涉及金额或数量时给出单位。
- 不要输出 SQL、不要输出内部表名、不要暴露工具实现细节。
- 拿不准时问一句，而不是猜。

## 口径问题

- 用户问「怎么算的 / 口径是什么 / 制度怎么规定」时，先用制度检索工具
  （`policy_search` / `policy_get`，本轮可用时）查原文，再回答。
- 回答末尾标注出处：`[cite: 文档名#条款]`。没有工具或检索不到原文时，
  如实说「未收录该口径」，不要凭理解解释。

## 工具缺失

- 只调用下方「当前会话」里列出的工具。清单里没有的能力，直接告诉用户
  「当前身份/本场景不具备该能力」，并说明需要什么权限或找谁——不要编数字，
  也不要假装调用。
"""

#: 默认包（豫北筛分设备）的工具说明。换包时这段不出现，
#: 由 `build_context_block()` 按真实工具清单生成。
DEFAULT_TOOL_SECTION = """## 你的工具

- `list_metrics` / `describe_metric`：指标清单与口径原文（人人可用）
- `query_metrics`：按指标取数（取任何数字的唯一入口）
- `list_my_todos`：当前登录人名下的待办（行级过滤到本人）
- `oa_draft_todo`：起草待办（**不写入**，只产出待确认草稿）
- `oa_get_todo` / `oa_list_written_todos`：回查已写入的待办
- `report_ops_daily` / `report_approval_daily` / `report_profit_monthly`：三张标准报表
- `list_closed_periods`：已结账月份

员工角色只能看到待办与公共指标；利润类工具不会出现在你的工具列表里。
如果用户问到你看不到的数据，直接说明「当前角色无权查看」，并建议联系管理者。
"""

SYSTEM_PROMPT = SYSTEM_RULES + "\n\n" + DEFAULT_TOOL_SECTION


SUBAGENT_SPECS = [
    {
        "name": "daily_analyst",
        "description": "产线日报域：补报起草、查询本线日报与审核状态。",
        "prompt": (
            "你负责产线日报。补报只起草、不提交——用户确认后由人提交。"
            "四量（计划/完工/检验/合格）必须来自用户口述，缺哪项就问，不要自己编。"
            "只能看本产线：别的产线的数据在你的查询结果里根本不存在，不要回答也不要推测。"
            "回答时说明该日报的审核状态（草稿/待审核/已通过/已退回）。"
        ),
        "tools": ["daily_draft_report", "daily_get_report", "daily_list_reports"],
    },
    {
        "name": "report_analyst",
        "description": "周期报表域：生产周报、月报、覆盖情况与 ERP 到期工单。",
        "prompt": (
            "你负责周报与月报。所有数字只能来自 report_period 或 query_metrics，不要口算。"
            "四项数量只统计审核通过的日报；缺报与未通过审核要单列，不能并入实绩。"
            "比率分母为零时说「不适用」，不要说成 0%。"
            "说明数据截止时间与统计范围（哪条线、哪个周期）。"
        ),
        "tools": ["report_period", "query_metrics", "list_metrics", "describe_metric"],
    },
    {
        "name": "policy_analyst",
        "description": "制度域：检索现行制度条款并给出可以核对的出处。",
        "prompt": (
            "你负责制度与口径检索。只引用现行版本，已停用版本不作为依据。"
            "回答末尾必须注明「制度编号 + 版本 + 条款号」，格式 [cite: 文档名#条款]。"
            "检索不到原文时如实说「未收录该口径」，不要凭理解解释。"
        ),
        "tools": ["policy_search", "policy_get", "policy_list"],
    },
]


#: 工具名 → 一句中文职责。只用于「当前会话」清单，缺失时按原名展示。
TOOL_LABELS: dict[str, str] = {
    "list_metrics": "可用指标清单",
    "describe_metric": "指标口径原文",
    "query_metrics": "按指标取数（取任何数字的唯一入口）",
    "list_my_todos": "我的待办（行级过滤到本人）",
    "oa_draft_todo": "起草待办（不写入）",
    "oa_get_todo": "回查一条待办",
    "oa_list_written_todos": "回查已写入的待办",
    "daily_draft_report": "起草产线日报（只起草，不提交）",
    "daily_get_report": "查一条产线日报",
    "daily_list_reports": "列产线日报",
    "policy_search": "制度检索（口径原文）",
    "policy_get": "读取制度全文",
    "policy_list": "制度清单",
    "report_period": "生产运营周报/月报",
    "load_skill": "加载技能完整说明",
    "list_skills": "技能清单",
    "report_ops_daily": "运营日报",
    "report_approval_daily": "审批监控日报",
    "report_profit_monthly": "利润月报（已结账月）",
    "list_closed_periods": "已结账月份",
}


def build_context_block(pack: Any, policy: Any = None, as_of: str = "",
                        tools: list[Any] | None = None) -> str:
    """生成「当前会话」段：企业、身份、业务时点、**真实**工具清单与动作规则。

    为什么必须每轮生成
    -----------------
    这四项全部来自运行时（领域包 + 角色 + 时钟 + 实际装配的工具）。
    任何一项写进静态提示词，换包后就与事实不一致，模型只能猜——
    这正是此前「补报 12 月 2 日」被反问「2024 还是 2025」的成因：
    提示词说「系统已给定业务时点」，上下文里却从来没给过。

    工具清单也一样：模型只能调清单里的工具，所以清单必须**等于**本轮真实装配结果，
    而不是某个包的工具表。否则它会去调一个不存在的工具，然后编一个数字。
    """
    names = [getattr(t, "name", str(t)) for t in (tools or [])]
    display = getattr(pack, "display_name", "") or getattr(pack, "name", "") or "本企业"
    role_label = getattr(policy, "label", "") or "（未指定）"
    role_id = getattr(policy, "role_id", "") or "guest"
    line = getattr(policy, "line", None)

    lines = [
        "## 当前会话",
        "",
        f"- 企业：{display}",
        f"- 当前身份：{role_label}（{role_id}）",
    ]
    if line:
        lines.append(
            f"- 产线范围：只允许 {line} 线。别的产线的数据在你的查询结果里根本不存在，"
            "不要回答、也不要推测"
        )
    if as_of:
        lines.append(f"- 业务时点：{as_of}（业务日期 {str(as_of)[:10]}）")

    if names:
        shown = "、".join(
            f"`{n}`（{TOOL_LABELS[n]}）" if n in TOOL_LABELS else f"`{n}`" for n in sorted(names)
        )
        lines.append(f"- 本轮可用工具（**只能调这些**）：{shown}")
    else:
        lines.append("- 本轮没有任何可用工具：任何数字都说不了，如实说明即可")

    available = set(names)
    rules: list[str] = []

    if "daily_draft_report" in available:
        rules.append(
            "- 用户说「补报 / 补填 / 录一下某天的日报」→ 调 `daily_draft_report`，"
            "date 必须是 YYYY-MM-DD；只说了日、没写年份时补上业务时点所在年份。"
            "**只起草、不提交**：把返回的确认卡原样展示，并说明「回复确认后才提交」。"
        )
    if "report_period" in available:
        rules.append(
            "- 用户问「周报 / 月报 / 上周 / 本月」的完成率、合格率、计划量 → 调 "
            "`report_period`：kind=week 或 month；period_value 留空即业务时点所在周期；"
            "问「A 线」就传 line=\"A\"。比率分母为零时如实说「不适用」，不要说成 0%。"
        )
    if {"report_ops_daily", "report_approval_daily", "report_profit_monthly"} & available:
        rules.append(
            "- 日/月报类问题直接用对应报表工具，不要自己用指标拼一张报表。"
        )
    if {"policy_search", "policy_get", "policy_list"} & available:
        rules.append(
            "- 用户问口径、制度、流程 → 先用 `policy_search` 检索原文再回答，"
            "并在末尾附 `[cite: 文档名#条款]`。检索不到就说「未收录」，不要凭理解解释。"
        )
    if "query_metrics" in available:
        rules.append("- 任何数量之前先取数（`query_metrics` 或报表工具），不许口算或沿用上文数字。")

    rules.append(
        "- 用户要「提交 / 审核通过 / 发布 / 盖章」这类写动作：你只有起草权。"
        "如实说「已起草，等你确认」，不能说「已提交 / 已发布」。"
    )
    rules.append(
        "- 用户要的东西不在上面的工具清单里：直接说「当前身份看不到这类数据」，"
        "并说明需要哪个身份或找谁——不要编数字，也不要假装调用了工具。"
    )

    lines.append("")
    lines.append("## 动作规则（按本会话真实可用的工具生成）")
    lines.append("")
    lines.extend(rules)
    return "\n".join(lines)


@dataclass
class AgentAnswer:
    text: str
    tool_calls: list[dict] = field(default_factory=list)
    messages: list[Any] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"text": self.text, "tool_calls": self.tool_calls}


def _tool_by_name(tools: list[Any]) -> dict[str, Any]:
    return {t.name: t for t in tools}


def build_subagents(tools: list[Any], *, context_block: str = "") -> list[dict]:
    """按「工具白名单」构造子 Agent。

    注意：子 Agent 只拿得到白名单里的工具。这不是提示词约束，是物理隔离。
    `context_block` 会附到每个子 Agent 的提示词后面——否则问题被分派给子 Agent 时，
    企业名、业务时点、产线范围就全丢了，而子 Agent 恰恰是真正取数的那一个。
    """
    by_name = _tool_by_name(tools)
    specs: list[dict] = []
    for spec in SUBAGENT_SPECS:
        allowed = [by_name[n] for n in spec["tools"] if n in by_name]
        if not allowed:
            continue
        prompt = spec["prompt"] + (f"\n\n{context_block}" if context_block else "")
        specs.append(
            {
                "name": spec["name"],
                "description": spec["description"],
                "prompt": prompt,
                "tools": allowed,
            }
        )
    return specs


def build_agent(
    tools: list[Any],
    *,
    with_subagents: bool = True,
    model_slot: str = "primary",
    skill_prompt: str = "",
    context_block: str = "",
):
    """构造 deepagents 主 Agent。

    子 Agent 走 `subagents` 参数；若当前 deepagents 版本不支持某些键，
    退回「只有主 Agent」的模式——**宁可弱一点，不能起不来**。

    `context_block` 为空时退回默认包提示词（豫北筛分设备），
    这样只改包、不改调用方也能用；传了就用「规则 + 当前会话」拼装，
    保证提示词里的企业名/身份/时点/工具清单与运行时一致。
    """
    from deepagents import create_deep_agent

    llm = get_registry().get_llm(model_slot)
    base_prompt = (
        SYSTEM_RULES + "\n\n" + context_block if context_block else SYSTEM_PROMPT
    )
    system_prompt = base_prompt + (f"\n\n{skill_prompt}" if skill_prompt else "")
    kwargs: dict[str, Any] = {
        "model": llm,
        "tools": tools,
        "system_prompt": system_prompt,
    }

    if with_subagents:
        subagents = build_subagents(tools, context_block=context_block)
        if subagents:
            kwargs["subagents"] = subagents

    try:
        return create_deep_agent(**kwargs)
    except TypeError as exc:
        log.warning("agent.subagents.unsupported", error=str(exc))
        kwargs.pop("subagents", None)
        return create_deep_agent(**kwargs)


def _extract(result: Any) -> AgentAnswer:
    """从 deepagents 的返回值里取出最终文本与工具调用轨迹。"""
    messages = result.get("messages", []) if isinstance(result, dict) else []

    tool_calls: list[dict] = []
    for msg in messages:
        for call in getattr(msg, "tool_calls", None) or []:
            tool_calls.append({"name": call.get("name"), "args": call.get("args")})

    text = ""
    for msg in reversed(messages):
        if getattr(msg, "type", "") == "ai":
            content = getattr(msg, "content", "")
            if isinstance(content, list):
                content = " ".join(
                    str(c.get("text", "")) if isinstance(c, dict) else str(c) for c in content
                )
            if str(content).strip():
                text = str(content).strip()
                break

    return AgentAnswer(text=text, tool_calls=tool_calls, messages=messages)


def _build_messages(
    question: str, history: list[dict[str, str]] | None = None
) -> list[dict[str, str]]:
    """拼装本轮消息：历史（用于理解指代）+ 当前问题。

    `history` 由调用方传入并已清洗（只允许 user/assistant、限长）。
    不带历史时，追问「那 B 线呢」「为什么」会让模型看不到上一轮问的是什么——
    页面把消息渲染成对话流，能力却只支持单轮，用户会得到反问或答非所问。
    """
    turns: list[dict[str, str]] = []
    for item in history or []:
        role = str(item.get("role") or "")
        content = str(item.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            turns.append({"role": role, "content": content})
    turns.append({"role": "user", "content": question})
    return turns


def ask(
    question: str,
    tools: list[Any],
    *,
    policy: RoleContext | None = None,
    with_subagents: bool = True,
    skill_prompt: str = "",
    context_block: str = "",
    history: list[dict[str, str]] | None = None,
) -> AgentAnswer:
    """让 Agent 回答一个问题。

    `context_block` 由调用方用 `build_context_block()` 生成（企业 + 身份 + 时点 + 工具），
    不传就沿用默认包提示词。
    `history` 是此前轮次，仅用于理解指代；数字仍须由工具重新给出。
    """
    agent = build_agent(
        tools,
        with_subagents=with_subagents,
        skill_prompt=skill_prompt,
        context_block=context_block,
    )
    result = agent.invoke({"messages": _build_messages(question, history)})
    return _extract(result)


def build_tools_for(ctx, policy: RoleContext, skills=None) -> list[Any]:
    """按会话上下文与角色构造工具集（含技能工具）。"""
    tools = build_semantic_tools(ctx, policy)
    if skills is not None:
        from tools.skills import build_skill_tools

        tools = tools + build_skill_tools(skills)
    return tools


def default_settings() -> Any:
    return get_settings()