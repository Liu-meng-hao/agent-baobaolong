"""OA 待办工具。

一个刻意的设计决定
------------------
**智能体只能起草（draft），不能提交（commit）。**

理由：题面要求「得到授权确认才写入」。如果 agent 手里有 commit 工具，
它就有可能在用户没说清的情况下自己"确认"掉——那就不叫人工确认了。

因此：
- `oa_draft_todo` 在 agent 工具集里（需要 oa.write 权限）；
- `oa_commit_todo` **不在 agent 工具集里**，只由 CLI / 页面的人工动作调用。

这不是能力缺失，是权限边界的体现：**写动作的执行者是"人"，不是"模型"**。
"""

from __future__ import annotations

from typing import Any

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from services.oa import OAWriter, describe_draft


class DraftArgs(BaseModel):
    title: str = Field(description="待办标题，一句话说清要做什么")
    owner: str = Field(description="负责人姓名")
    due_at: str = Field(description="期限，ISO 格式，如 2026-09-18T18:00:00+08:00")
    requirement: str = Field(description="处理要求：具体要对方做什么、交付什么")
    related_no: str | None = Field(default=None, description="关联单号，如 SO-202609-0201")
    dept: str | None = Field(default=None, description="责任部门")


class TodoNoArgs(BaseModel):
    todo_no: str = Field(description="待办编号，如 OA-TD-2026-20001")


class EmptyArgs(BaseModel):
    pass


def build_oa_tools(writer: OAWriter, policy: Any) -> list[Any]:
    """构造草稿类工具（不含提交）。"""

    @tool("oa_draft_todo", args_schema=DraftArgs)
    def oa_draft_todo(
        title: str,
        owner: str,
        due_at: str,
        requirement: str,
        related_no: str | None = None,
        dept: str | None = None,
    ) -> dict:
        """起草一条 OA 跟进待办，**不会真正写入**。

        用法：用户说「把这几单的核实跟进派给张工，周五前回复」时调用它，
        把关联对象、负责人、期限、处理要求四项填清楚。

        返回里包含 `draft_id` 与一张"确认卡"。你**必须**把确认卡的四个字段
        原样展示给用户，并明确告诉他：「回复确认后我才会创建」。
        在用户明确同意之前，不要声称待办已创建。
        """
        from semantic.policy import PermissionDenied

        try:
            draft = writer.draft(
                title=title,
                owner=owner,
                due_at=due_at,
                requirement=requirement,
                related_no=related_no,
                dept=dept,
            )
        except PermissionDenied as exc:
            return {"error": f"越权：{exc}", "kind": "permission_denied"}

        return {
            "draft_id": draft.draft_id,
            "status": "pending_confirmation",
            "card": describe_draft(draft),
            "fields": draft.to_dict(),
            "next_step": (
                f"用户确认后执行：agentctl todo confirm {draft.draft_id}"
                "（或点击页面上的「确认创建」）"
            ),
        }

    @tool("oa_get_todo", args_schema=TodoNoArgs)
    def oa_get_todo(todo_no: str) -> dict:
        """回查一条已写入的待办，返回编号、负责人、期限、状态与创建时间。"""
        record = writer.get(todo_no)
        if record is None:
            return {"error": f"未找到待办 {todo_no}", "kind": "not_found"}
        return {"record": record}

    @tool("oa_list_written_todos", args_schema=EmptyArgs)
    def oa_list_written_todos() -> dict:
        """列出本队写入 OA 的待办（不含素材自带的历史待办）。"""
        items = writer.list_mine(limit=20)
        return {"count": len(items), "items": items}

    tools = [oa_draft_todo, oa_get_todo, oa_list_written_todos]
    # 写权限不足时，连草稿工具都不给——想越权没有素材
    if not policy.can("oa.write"):
        return []
    return tools


# agent 工具集里**永远不含**提交工具。这个集合只用于文档与测试断言。
AGENT_TOOL_NAMES = {"oa_draft_todo", "oa_get_todo", "oa_list_written_todos"}
HUMAN_ONLY_TOOL_NAMES = {"oa_commit_todo"}