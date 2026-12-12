"""MCP 测试：服务端的工具边界与客户端的配置契约。

两条核心性质：
1. **服务端只暴露只读工具**——写入必须留在进程内走 HITL，不能做成网络接口；
2. **身份在服务端启动时确定**——工具参数不接受 role，否则权限就是假的。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from mcp_server.semantic_server import build_server
from tools.mcp_client import build_client_config


def run(coro):
    return asyncio.run(coro)


def text_of(out) -> str:
    """把 call_tool 的返回拆成文本。"""
    content = out[0] if isinstance(out, tuple) else out
    first = content[0]
    return getattr(first, "text", str(first))


@pytest.fixture(scope="module", autouse=True)
def _default_pack():
    """本文件断言的是 default 包（manager/employee、业务时点 2026-09-16）。

    现场 .env 可能设成 `PACK=wx` 做演示，测试不能跟着环境漂。
    """
    from core.config import get_settings

    settings = get_settings()
    before = (settings.pack, settings.business_now)
    settings.pack = "default"
    settings.business_now = "2026-09-16T08:30:00+08:00"
    yield
    settings.pack, settings.business_now = before


@pytest.fixture(scope="module")
def server():
    return build_server("manager")


@pytest.fixture(scope="module")
def employee_server():
    return build_server("employee")


# ============ 工具集 ============


def test_server_builds(server):
    assert server.name == "agent-base-semantic"


def test_tools_registered(server):
    tools = run(server.list_tools())
    names = {t.name for t in tools}
    assert names == {
        "list_metrics",
        "describe_metric",
        "query_metrics",
        "ops_daily_report",
        "approval_daily_report",
        "profit_monthly_report",
        "session_info",
    }


def test_wx_pack_tools_follow_pack_capability(monkeypatch, tmp_path):
    """工具集按包能力裁剪：wx 包暴露周报/月报，不暴露 default 的三张报表。

    否则在 wx 包下调 ops_daily_report 会返回「越权」——把「本包没这能力」
    说成「你没权限」，与 pack.yaml 的同一条教训相违。
    """
    from core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "pack", "wx")
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "wx_mcp.db"))
    names = {t.name for t in run(build_server("supervisor").list_tools())}
    assert "period_report" in names
    assert "ops_daily_report" not in names
    assert "approval_daily_report" not in names
    assert "profit_monthly_report" not in names


def test_no_write_tools_exposed(server):
    """写入工具绝不能出现在 MCP 服务端——网络接口不能承担 HITL 确认。"""
    names = {t.name for t in run(server.list_tools())}
    for forbidden in ("oa_draft_todo", "oa_commit_todo", "oa_get_todo"):
        assert forbidden not in names


def test_tools_have_descriptions(server):
    """工具描述是模型选对工具的唯一依据，不能为空。"""
    for t in run(server.list_tools()):
        assert t.description and t.description.strip(), f"{t.name} 缺描述"


# ============ 调用 ============


def test_session_info(server):
    out = json.loads(text_of(run(server.call_tool("session_info", {}))))
    assert out["role"] == "manager"
    assert out["as_of"].startswith("2026-09-16")
    assert out["data_version"]


def test_list_metrics(server):
    items = json.loads(text_of(run(server.call_tool("list_metrics", {}))))
    assert items
    assert {"id", "name", "scope"} <= set(items[0])


def test_query_metrics_returns_evidence(server):
    out = json.loads(
        text_of(
            run(
                server.call_tool(
                    "query_metrics",
                    {"metrics": ["planned_ship_orders"], "date": "2026-09-16"},
                )
            )
        )
    )
    assert out["values"][0]["value"] == 5.0
    assert out["evidence"]["data_version"]
    assert out["evidence"]["as_of"]


def test_profit_report_refuses_unclosed_period(server):
    out = json.loads(
        text_of(run(server.call_tool("profit_monthly_report", {"period": "2026-09"})))
    )
    assert out.get("kind") == "unclosed_period"
    assert "尚未结账" in out["error"]


def test_unknown_metric_reports_available(server):
    out = json.loads(
        text_of(run(server.call_tool("describe_metric", {"metric_id": "nope"})))
    )
    assert "available" in out


# ============ 身份边界 ============


def test_employee_server_denies_profit(employee_server):
    out = json.loads(text_of(run(employee_server.call_tool("profit_monthly_report", {}))))
    assert "error" in out
    assert "越权" in out["error"]


def test_employee_server_hides_metrics(employee_server):
    items = json.loads(text_of(run(employee_server.call_tool("list_metrics", {}))))
    assert items == [], "员工身份不应看到任何运营/利润指标"


# ============ 客户端配置 ============


def test_client_config_stdio():
    cfg = build_client_config(
        {"semantic": {"transport": "stdio", "command": "python", "args": ["-m", "x"]}}
    )
    assert cfg["semantic"]["command"] == "python"
    assert cfg["semantic"]["args"] == ["-m", "x"]


def test_client_config_http_with_headers():
    cfg = build_client_config(
        {
            "remote": {
                "transport": "http",
                "url": "http://127.0.0.1:9100/mcp",
                "headers": {"Authorization": "Bearer t"},
            }
        }
    )
    assert cfg["remote"]["url"].endswith("/mcp")
    assert cfg["remote"]["headers"]["Authorization"] == "Bearer t"


def test_client_config_rejects_bad_transport():
    with pytest.raises(ValueError):
        build_client_config({"x": {"transport": "carrier-pigeon"}})


def test_client_config_requires_command_or_url():
    with pytest.raises(ValueError):
        build_client_config({"x": {"transport": "stdio"}})
    with pytest.raises(ValueError):
        build_client_config({"x": {"transport": "http"}})


def test_empty_config_returns_empty():
    assert build_client_config({}) == {}