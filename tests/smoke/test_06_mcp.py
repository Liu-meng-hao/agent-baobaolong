"""冒烟 06：MCP 客户端可用。

对应 docs/01 第 9 节第 6 条。

P0 只验证「能装、能构造、工具加载函数在」。
真实的 stdio 子进程连接在受限沙箱下会因管道受限而失败（平台限制，非代码问题），
因此放到 `integration` 标记里，默认跳过。
"""

from __future__ import annotations

import pytest


def test_multiserver_client_constructs() -> None:
    from langchain_mcp_adapters.client import MultiServerMCPClient

    client = MultiServerMCPClient(
        {
            "demo": {
                "transport": "stdio",
                "command": "python",
                "args": ["-c", "print('ok')"],
            }
        }
    )
    assert client is not None


def test_load_mcp_tools_importable() -> None:
    from langchain_mcp_adapters.tools import load_mcp_tools

    assert callable(load_mcp_tools)


def test_http_transport_config_accepted() -> None:
    """演示「接模拟接口」用 streamable HTTP，这里验证配置形状被接受。"""
    from langchain_mcp_adapters.client import MultiServerMCPClient

    client = MultiServerMCPClient(
        {
            "remote": {
                "transport": "http",
                "url": "http://127.0.0.1:9000/mcp",
                "headers": {"Authorization": "Bearer demo"},
            }
        }
    )
    assert client is not None


@pytest.mark.integration
@pytest.mark.skip(reason="需要真实 MCP server 与可用管道，P4 阶段在完整权限下验证")
def test_stdio_server_lists_tools() -> None:  # pragma: no cover
    pass
