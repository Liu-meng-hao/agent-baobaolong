"""记忆与口径变更提案的工具 + CLI 便捷函数。

为什么口径提案要有工具
--------------------
用户说「我们的大单是 50 万以上」，这是一次**口径澄清**，不是偏好。
如果 Agent 只能写记忆，它就会把口径写进记忆，制造第二真相源。
所以给 Agent 一个 `propose_metric_change` 工具——它只能**提议**，
真正生效必须由人确认（与待办写入同样的模式）。
"""

from __future__ import annotations

from typing import Any

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from memory.policy import MemoryPolicy
from memory.proposal import ProposalQueue


class PreferenceArgs(BaseModel):
    key: str = Field(description="偏好键，如 granularity / default_view")
    value: str = Field(description="偏好值，如 quarter / ops")


class AliasArgs(BaseModel):
    alias: str = Field(description="用户口语，如「大单」")
    target: str = Field(description="实际含义，如「金额大于 50 万的订单」")


class NoteArgs(BaseModel):
    key: str = Field(description="经验标识，简短英文，如 cost_spike")
    text: str = Field(description="一条经验，一句话说清")


class ProposeArgs(BaseModel):
    metric_id: str = Field(description="要改的指标 id，如 planned_ship_orders")
    field: str = Field(description="要改的字段，通常为 rule_doc 或 unit")
    new_value: str = Field(description="新的口径描述")
    reason: str = Field(description="为什么改，引用用户原话或业务依据")


class EmptyArgs(BaseModel):
    pass


def build_memory_tools(
    memory: MemoryPolicy, proposals: ProposalQueue, registry, user_id: str, policy: Any
) -> list[Any]:
    """构造记忆类工具。

    三条边界：
    1. `remember_preference` 只在用户**明确表达**偏好时调，不猜测；
    2. `propose_metric_change` 只生成提案，**不生效**；
    3. `remember_note` 只写草稿区，需人工采纳。

    任何工具都不能写数值——这是铁律。
    """

    @tool("remember_preference", args_schema=PreferenceArgs)
    def remember_preference(key: str, value: str) -> dict:
        """记录用户明确表达的偏好（如「以后利润都按季度看」）。

        仅在用户自己说出偏好时使用；不要从一次查询里推断偏好。
        返回后请向用户复述一次，确认理解无误。
        """
        entry = memory.remember_preference(user_id, key, value, confirmed_by=user_id)
        return {
            "saved": True,
            "key": f"pref.{key}",
            "value": value,
            "note": "已记住该偏好，后续同类问题会默认按此处理。",
            "entry_id": entry.id,
        }

    @tool("remember_alias", args_schema=AliasArgs)
    def remember_alias(alias: str, target: str) -> dict:
        """记录用户对某个说法的定义（如「大单」= 金额 > 50 万）。"""
        entry = memory.remember_alias(user_id, alias, target, confirmed_by=user_id)
        return {"saved": True, "alias": alias, "target": target, "entry_id": entry.id}

    @tool("remember_note", args_schema=NoteArgs)
    def remember_note(key: str, text: str) -> dict:
        """把一条分析经验写入**草稿区**（需人工采纳才生效）。

        用于记录「这次发现的重要线索」，如「成本上升疑似原材料涨价，待凭证验证」。
        注意：草稿不会立即影响后续回答，需人工点采纳。
        """
        entry = memory.propose_note(key, text)
        return {
            "saved": True,
            "status": "draft",
            "entry_id": entry.id,
            "note": "已写入草稿区，需人工采纳后才影响后续回答。",
        }

    @tool("propose_metric_change", args_schema=ProposeArgs)
    def propose_metric_change(metric_id: str, field: str, new_value: str, reason: str) -> dict:
        """提议修改某个指标的**口径**（不会立即生效，必须人工确认）。

        用于用户澄清口径的场景，如「我们的『大单』其实是 50 万以上」。
        不要用它改数值——口径变更只影响「怎么算」，不影响历史快照。
        """
        if metric_id not in registry:
            return {"error": f"未定义指标：{metric_id}", "kind": "unknown_metric"}

        metric = registry.get(metric_id)
        impact = proposals.compute_impact(registry, metric_id)
        proposal = proposals.propose(
            metric_id=metric_id,
            field=field,
            new_value=new_value,
            old_value=str(getattr(metric, field, "") or ""),
            reason=reason,
            proposed_by=policy.role_id,
            impact=impact,
        )
        return {
            "proposed": True,
            "status": "pending_confirmation",
            "proposal_id": proposal.id,
            "card": proposal.card(),
            "note": "这是提案，尚未生效。人工确认后才会改动口径。",
        }

    tools = [remember_preference, remember_alias, remember_note]
    # 口径变更需要写权限（它改的是全系统口径）
    if policy.can("oa.write"):
        tools.append(propose_metric_change)
    return tools


def memory_summary(memory: MemoryPolicy, user_id: str) -> dict[str, Any]:
    """给页面/CLI 用的记忆概览。"""
    entries = memory.store.list("user", user_id)
    drafts = memory.store.list_by_status("draft")
    return {
        "user_id": user_id,
        "entries": [e.to_dict() for e in entries],
        "drafts": [e.to_dict() for e in drafts],
        "injection": memory.build_injection(user_id).text,
    }