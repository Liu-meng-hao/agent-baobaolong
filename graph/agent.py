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


SYSTEM_PROMPT = """你是「豫北筛分设备」的经营管理助手。你的用户是企业管理者或普通员工。

## 铁律

1. **任何数字都必须来自工具**。不许凭印象、凭常识、凭上文给出数值。
   工具返回什么就用什么；工具报错就如实说明，不要猜。
2. **缺失就是缺失**。工具返回 `value: null` 或 `status: "pending_verify"` 时，
   如实说「该数据缺失/待核实」，**绝对不要补 0 或用估算值填充**。
3. **冲突不裁决**。若同一事实在不同系统里矛盾（例如 ERP 显示已出库、MES 显示未完工），
   把两个说法并列呈现，标「待核实」，让用户决定，不要自己选一个。
4. **口径以工具为准**。用户问「已发货怎么算」时，调用 `describe_metric` 取口径原文，
   不要凭理解解释。
5. **未结账不给利润**。工具拒绝未结账月份时，把拒绝原因原样转述。

## 时间

- 系统已给定**业务时点**，不要把系统当前日期当作业务日期。
- 用户说「今天/昨天/某月」时，换算成具体日期再传给工具。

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

## 你的工具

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


SUBAGENT_SPECS = [
    {
        "name": "ops_analyst",
        "description": "运营与交付域：订单、出库、工单、质检相关的取数与解释。",
        "prompt": (
            "你负责运营与交付域。只使用运营类工具取数，"
            "不要涉及财务金额。回答时说明数据截至时间。"
        ),
        "tools": ["query_metrics", "report_ops_daily", "describe_metric", "list_metrics"],
    },
    {
        "name": "approval_analyst",
        "description": "审批与时限域：审批分级、超时、待办跟进。",
        "prompt": (
            "你负责审批与时限域。分级基准是业务时点而不是系统时间；"
            "缺办理期限的审批标「时限待核实」，不要推算。"
        ),
        "tools": ["query_metrics", "report_approval_daily", "describe_metric"],
    },
    {
        "name": "profit_analyst",
        "description": "财务与利润域：已结账月的营收、成本、费用、利润与变动归因。",
        "prompt": (
            "你负责财务域。只统计已结账月份；未结账必须拒绝并说明原因。"
            "变动必须分解到科目并追溯凭证。"
        ),
        "tools": ["query_metrics", "report_profit_monthly", "describe_metric", "list_closed_periods"],
    },
]


@dataclass
class AgentAnswer:
    text: str
    tool_calls: list[dict] = field(default_factory=list)
    messages: list[Any] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"text": self.text, "tool_calls": self.tool_calls}


def _tool_by_name(tools: list[Any]) -> dict[str, Any]:
    return {t.name: t for t in tools}


def build_subagents(tools: list[Any]) -> list[dict]:
    """按「工具白名单」构造子 Agent。

    注意：子 Agent 只拿得到白名单里的工具。这不是提示词约束，是物理隔离。
    """
    by_name = _tool_by_name(tools)
    specs: list[dict] = []
    for spec in SUBAGENT_SPECS:
        allowed = [by_name[n] for n in spec["tools"] if n in by_name]
        if not allowed:
            continue
        specs.append(
            {
                "name": spec["name"],
                "description": spec["description"],
                "prompt": spec["prompt"],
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
):
    """构造 deepagents 主 Agent。

    子 Agent 走 `subagents` 参数；若当前 deepagents 版本不支持某些键，
    退回「只有主 Agent」的模式——**宁可弱一点，不能起不来**。
    """
    from deepagents import create_deep_agent

    llm = get_registry().get_llm(model_slot)
    system_prompt = SYSTEM_PROMPT + (f"\n\n{skill_prompt}" if skill_prompt else "")
    kwargs: dict[str, Any] = {
        "model": llm,
        "tools": tools,
        "system_prompt": system_prompt,
    }

    if with_subagents:
        subagents = build_subagents(tools)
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


def ask(
    question: str,
    tools: list[Any],
    *,
    policy: RoleContext | None = None,
    with_subagents: bool = True,
    skill_prompt: str = "",
) -> AgentAnswer:
    """让 Agent 回答一个问题。"""
    agent = build_agent(tools, with_subagents=with_subagents, skill_prompt=skill_prompt)
    result = agent.invoke({"messages": [{"role": "user", "content": question}]})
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