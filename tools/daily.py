"""日报补报工具（只给草稿，不给提交/审核）。

同一个权限边界，换了个对象
--------------------------
`tools/oa.py` 的约定是「智能体只能起草，不能确认」：确认是人的动作。
日报也一样——`submit` 是「我确认这四个数没问题，交上去审」，
`approve` 是主管的签发权。这三步只要交给了模型，
「人工确认」这一环就不存在了。

所以 agent 工具集里只有：
- `daily_draft_report`：把用户口述的四个数整理成草稿（缺项直接报错，不猜）；
- `daily_get_report` / `daily_list_reports`：查本线日报与审核状态（R2 的后半句）。
"""

from __future__ import annotations

from typing import Any

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from services.daily_report import DailyReportWriter, describe_draft


class DailyDraftArgs(BaseModel):
    date: str = Field(description="日报日期，YYYY-MM-DD")
    line_id: str = Field(description="产线，A 或 B；填报员只能填自己那条线")
    planned_qty: int = Field(description="计划量（件），非负整数")
    completed_qty: int = Field(description="完工量（件），非负整数，允许超过计划量")
    inspected_qty: int = Field(description="检验量（件），不得超过完工量")
    qualified_qty: int = Field(description="合格量（件），不得超过检验量")
    note: str = Field(default="", description="异常说明，可空")


class DailyKeyArgs(BaseModel):
    date: str = Field(description="日报日期，YYYY-MM-DD")
    line_id: str = Field(description="产线，A 或 B")


class DailyListArgs(BaseModel):
    status: str | None = Field(
        default=None, description="按状态过滤：draft / submitted / approved / returned"
    )
    limit: int = Field(default=20, description="条数上限")


def build_daily_tools(writer: DailyReportWriter, policy: Any) -> list[Any]:
    """构造日报草稿与查询工具（不含提交/审核）。"""

    @tool("daily_draft_report", args_schema=DailyDraftArgs)
    def daily_draft_report(
        date: str,
        line_id: str,
        planned_qty: int,
        completed_qty: int,
        inspected_qty: int,
        qualified_qty: int,
        note: str = "",
    ) -> dict:
        """补报一条日报草稿，**不会提交、不进实绩**。

        用户说「补一下 12 月 2 日 A 线的日报」时调用它。
        四个数字必须来自用户口述；用户没说的不要自己编，
        少一个就先把缺项告诉他，等他补齐再调用。

        返回里有一张确认卡，你**必须**把日期/产线/四个数量原样展示，
        并说明「回复确认后才提交待审」。用户明确同意前，不要说已提交。
        """
        from semantic.policy import PermissionDenied

        try:
            draft = writer.draft(
                date=date,
                line_id=line_id,
                planned_qty=planned_qty,
                completed_qty=completed_qty,
                inspected_qty=inspected_qty,
                qualified_qty=qualified_qty,
                note=note,
            )
        except PermissionDenied as exc:
            return {"error": f"越权：{exc}", "kind": "permission_denied"}
        except ValueError as exc:
            return {"error": str(exc), "kind": "invalid"}

        return {
            "status": "pending_confirmation",
            "card": describe_draft(draft),
            "fields": draft.to_dict(),
            "next_step": (
                f"用户确认后执行：agentctl --pack wx daily submit "
                f"--date {draft.date} --line {draft.line_id}"
            ),
        }

    @tool("daily_get_report", args_schema=DailyKeyArgs)
    def daily_get_report(date: str, line_id: str) -> dict:
        """查某一天某条线的日报与审核状态（本线/主管可查）。"""
        from semantic.policy import PermissionDenied

        try:
            record = writer.get(date=date, line_id=line_id)
        except PermissionDenied as exc:
            return {"error": f"越权：{exc}", "kind": "permission_denied"}
        except ValueError as exc:
            return {"error": str(exc), "kind": "invalid"}
        if record is None:
            return {"error": f"未找到 {date} {line_id} 线的日报", "kind": "not_found"}
        return {"record": record}

    @tool("daily_list_reports", args_schema=DailyListArgs)
    def daily_list_reports(status: str | None = None, limit: int = 20) -> dict:
        """列出本线（填报员）或全部（主管）的日报，可按状态过滤。

        除了本队补报/审核过的记录，也会带上**源数据里**同状态的日报——
        用户问「哪一条线还有日报没通过审核」时，答案在源数据里（共 9 条
        submitted），只看写入层会漏掉。每条都带 source_layer 标明来源。
        """
        from semantic.policy import PermissionDenied

        try:
            items = writer.list_mine(status=status, limit=limit, include_source=True)
        except PermissionDenied as exc:
            return {"error": f"越权：{exc}", "kind": "permission_denied"}
        return {"count": len(items), "items": items}

    tools = [daily_draft_report, daily_get_report, daily_list_reports]
    if not policy.can("daily.read"):
        return []

    # 没有写权限就把草稿工具摘掉——想越权也没有工具可调
    if not policy.can("daily.write"):
        return [daily_get_report, daily_list_reports]
    return tools


#: agent 工具集里永远不含提交/审核：执行者是人，不是模型
AGENT_TOOL_NAMES = {"daily_draft_report", "daily_get_report", "daily_list_reports"}
HUMAN_ONLY_ACTIONS = {"submit", "approve", "return"}
