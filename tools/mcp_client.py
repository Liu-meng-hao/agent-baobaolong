"""MCP 客户端：把外部 MCP 服务端的工具接进本底座。

用途有二：
1. **接模拟接口**：现场用 `config/mcp.yaml` 指到一个本地/远程 MCP 服务端，
   工具就长进来了，不用改代码；
2. **可替换性演示**：把 mcp-data 换成一个真实数据库的 server，上层不动。

注意：stdio 传输需要子进程管道，某些受限环境会失败；
本模块只负责「按配置构造」，是否连得通由运行环境决定。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from core.config import get_settings
from core.logging import get_logger

log = get_logger("mcp.client")


def load_config(path: Path | None = None) -> dict[str, Any]:
    """读 MCP 服务端配置。

    格式（config/mcp.yaml）：
        servers:
          semantic:
            transport: stdio
            command: python
            args: ["-m", "mcp_server.semantic_server"]
          remote:
            transport: http
            url: http://127.0.0.1:9100/mcp
    """
    settings = get_settings()
    cfg_path = path or (settings.config_dir / "mcp.yaml")
    if not cfg_path.exists():
        return {"servers": {}}
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    return {"servers": dict(data.get("servers", {}) or {})}


def build_client_config(servers: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """把 yaml 配置转成 MultiServerMCPClient 需要的形状。

    做一次显式校验：transport 必须是已知值，否则给出可读错误，
    而不是让它在连接时才崩。
    """
    allowed = {"stdio", "http", "streamable-http", "sse"}
    out: dict[str, dict[str, Any]] = {}
    for name, cfg in servers.items():
        transport = str(cfg.get("transport", "stdio"))
        if transport not in allowed:
            raise ValueError(
                f"MCP 服务端 {name} 的 transport={transport!r} 不支持，可选 {sorted(allowed)}"
            )
        entry: dict[str, Any] = {"transport": transport}
        if transport == "stdio":
            if not cfg.get("command"):
                raise ValueError(f"MCP 服务端 {name} 使用 stdio 但缺少 command")
            entry["command"] = cfg["command"]
            entry["args"] = list(cfg.get("args", []) or [])
            if cfg.get("env"):
                entry["env"] = dict(cfg["env"])
        else:
            if not cfg.get("url"):
                raise ValueError(f"MCP 服务端 {name} 使用 {transport} 但缺少 url")
            entry["url"] = cfg["url"]
            if cfg.get("headers"):
                entry["headers"] = dict(cfg["headers"])
        out[name] = entry
    return out


async def aopen_tools(servers: dict[str, Any] | None = None) -> list[Any]:
    """异步加载 MCP 工具（返回的是 LangChain Tool 列表）。"""
    from langchain_mcp_adapters.client import MultiServerMCPClient

    cfg = build_client_config(servers if servers is not None else load_config()["servers"])
    if not cfg:
        return []
    client = MultiServerMCPClient(cfg)
    tools = await client.get_tools()
    log.info("mcp.tools.loaded", count=len(tools), servers=list(cfg))
    return tools


def open_tools_sync(servers: dict[str, Any] | None = None) -> list[Any]:
    """同步入口（内部跑一个事件循环）。便于 CLI 调用。"""
    import asyncio

    return asyncio.run(aopen_tools(servers))