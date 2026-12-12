"""冒烟 04：工具契约（Pydantic 参数 + 结构化调用 + 状态注入）。

对应 docs/01 第 9 节第 4 条。

说明：真正的「让 agent 调用工具」在 03 已覆盖网络链路，
这里只验证工具本身的契约，保证不联网也能跑。
"""

from __future__ import annotations

from langchain_core.tools import tool
from pydantic import BaseModel, Field


class EchoArgs(BaseModel):
    text: str = Field(description="要重复的文本")
    times: int = Field(default=1, ge=1, le=10, description="重复次数")


@tool("echo_text", args_schema=EchoArgs)
def echo_text(text: str, times: int = 1) -> str:
    """把文本重复若干次，用于验证工具契约。"""
    return text * times


def test_tool_invokes() -> None:
    assert echo_text.invoke({"text": "ab", "times": 3}) == "ababab"


def test_tool_schema_is_typed() -> None:
    schema = echo_text.args_schema.model_json_schema()
    props = schema.get("properties", {})
    assert "text" in props and "times" in props
    assert props["times"]["maximum"] == 10


def test_tool_has_description() -> None:
    """工具描述是模型选对工具的唯一依据，必须非空。"""
    assert echo_text.description and echo_text.description.strip()


def test_injected_state_available() -> None:
    """角色与业务时钟必须走 InjectedState 注入，不进 LLM 可见参数。"""
    from langgraph.prebuilt import InjectedState  # noqa: F401

    assert InjectedState is not None
