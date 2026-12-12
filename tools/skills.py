"""技能工具：清单已在系统提示里，这里只负责「按需加载正文」。

这是渐进披露的关键一环：
- 清单（name + description）常驻系统提示，成本极低；
- 正文只有命中时才加载，避免每轮付费。
"""

from __future__ import annotations

from typing import Any

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from skills.registry import SkillRegistry


class SkillNameArgs(BaseModel):
    name: str = Field(description="技能名，如 ops_daily_report")


class EmptyArgs(BaseModel):
    pass


def build_skill_tools(registry: SkillRegistry, policy: Any | None = None) -> list[Any]:
    """构造技能工具。

    注意这里**不做权限过滤**：技能是「怎么回答」的方法论，不含数据，人人可读。
    真正的数据权限在取数工具上。
    """

    @tool("load_skill", args_schema=SkillNameArgs)
    def load_skill(name: str) -> dict:
        """加载某个技能的完整说明（口径要点、回答结构、红线）。

        系统提示里只给了技能清单；判断某个技能适用时，先调用本工具取全文，
        再照着其中的步骤与红线回答。**不要凭记忆复述技能内容。**
        """
        try:
            meta = registry.load(name)
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc), "available": registry.names}
        return {
            "name": meta.name,
            "version": meta.version,
            "allowed_tools": meta.allowed_tools,
            "body": meta.full(),
        }

    @tool("list_skills", args_schema=EmptyArgs)
    def list_skills() -> dict:
        """列出全部可用技能（只有名称与一句何时使用）。"""
        return {"skills": registry.summaries()}

    return [load_skill, list_skills]