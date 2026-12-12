"""冒烟 03：deepagents 主 Agent 能起来并回一句话。

对应 docs/01 第 9 节第 3 条。需要外网 + 有效 API key。
"""

from __future__ import annotations

import pytest

from core.config import get_settings

pytestmark = pytest.mark.network


@pytest.fixture(scope="module")
def settings_or_skip():
    s = get_settings()
    if not s.has_llm_credentials:
        pytest.skip("未配置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL，跳过联网用例")
    return s


def test_deep_agent_replies(settings_or_skip) -> None:
    from deepagents import create_deep_agent

    from core.llm import get_registry

    llm = get_registry().get_llm("primary")
    agent = create_deep_agent(
        model=llm,
        tools=[],
        system_prompt="你是企业经营管理助手。请用一句中文回答。",
    )

    result = agent.invoke({"messages": [{"role": "user", "content": "你好，请回复「就绪」两个字。"}]})

    messages = result.get("messages") if isinstance(result, dict) else None
    assert messages, f"返回结构异常：{type(result)}"
    last = messages[-1]
    content = getattr(last, "content", "")
    if isinstance(content, list):
        content = " ".join(str(c.get("text", "")) if isinstance(c, dict) else str(c) for c in content)
    assert content.strip(), "模型返回为空"


def test_registry_resolves_slots(settings_or_skip) -> None:
    from core.llm import get_registry

    reg = get_registry()
    reg.discover()
    assert reg.resolve("primary"), "primary 槽位未解析到模型"
    assert reg.available_models(), "端点未返回任何可用模型"
