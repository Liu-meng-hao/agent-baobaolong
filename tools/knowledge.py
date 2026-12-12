"""制度检索与引用工具（P2 / KN-03 §3.1）。

可见范围按身份收窄：
- 公开制度（audience=public）：四个身份都可查；
- 主管专用制度（audience=lead，如 KN-04 审核留档规范）：只有持
  `policy.read.lead` 的主管可查。

停用制度默认不返回（`include_historical` 显式开启才会出现，并带「已停用」标记）。
"""

from __future__ import annotations

from typing import Any

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from data.knowledge import load


class SearchArgs(BaseModel):
    query: str = Field(description="要查的口径/制度关键词，如「合格率」「退回」「发布版本」")
    top_k: int = Field(default=3, description="返回条款数上限")
    include_historical: bool = Field(
        default=False, description="是否包含已停用版本（默认不包含，避免误用旧口径）"
    )


class CiteArgs(BaseModel):
    clause: str = Field(description="条款键，如 KN-01.1.2；可用 policy_search 查到")


class ListArgs(BaseModel):
    include_historical: bool = Field(default=False, description="是否列出已停用版本")


def _audiences(policy: Any) -> set[str]:
    visible = {"public"}
    if policy.can("policy.read.lead"):
        visible.add("lead")
    return visible


def build_knowledge_tools(ctx: Any, policy: Any) -> list[Any]:
    kb = load(ctx.pack)
    visible = _audiences(policy)

    @tool("policy_search", args_schema=SearchArgs)
    def policy_search(query: str, top_k: int = 3, include_historical: bool = False) -> dict:
        """检索制度原文，返回条款键、出处与正文。

        回答「合格率怎么算」「退回有什么要求」这类问题时**先查这里**，
        再按返回的 `cite` 原样给出处；不要凭记忆编口径。
        若结果里出现「已停用」，必须提醒用户该版本已停用、以现行版为准。
        """
        if not policy.can("policy.read"):
            return {"error": "越权：缺少 policy.read", "kind": "permission_denied"}
        hits = kb.search(
            query,
            top_k=max(1, min(top_k, 10)),
            include_historical=include_historical,
            audiences=visible,
        )
        if not hits:
            return {
                "error": "没有检索到相关制度条款",
                "kind": "not_found",
                "hint": "换个关键词（如「计划完成率」「应报日历」「发布版本」）再试",
            }
        return {"count": len(hits), "clauses": [c.to_dict() | {"score": s} for c, s in hits]}

    @tool("policy_get", args_schema=CiteArgs)
    def policy_get(clause: str) -> dict:
        """按条款键取原文（如 KN-01.1.2），用于核对引用是否准确。"""
        if not policy.can("policy.read"):
            return {"error": "越权：缺少 policy.read", "kind": "permission_denied"}
        found = kb.get(clause)
        if found is None:
            return {"error": f"未找到条款：{clause}", "kind": "not_found"}
        if found.audience not in visible:
            return {"error": f"越权：{clause} 属于主管专用制度", "kind": "permission_denied"}
        return found.to_dict()

    @tool("policy_list", args_schema=ListArgs)
    def policy_list(include_historical: bool = False) -> dict:
        """列出当前身份可见的制度条款清单。"""
        if not policy.can("policy.read"):
            return {"error": "越权：缺少 policy.read", "kind": "permission_denied"}
        items = kb.listing(include_historical=include_historical, audiences=visible)
        return {"count": len(items), "items": items}

    return [policy_search, policy_get, policy_list]
