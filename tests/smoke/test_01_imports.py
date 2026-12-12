"""冒烟 01：核心包可导入，且版本落在锁定区间内。

对应 docs/01-依赖与版本锁定清单.md 第 9 节第 1 条。
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as pkg_version

import pytest


def _v(name: str) -> str:
    try:
        return pkg_version(name)
    except PackageNotFoundError:
        pytest.fail(f"缺少依赖：{name}")


def test_core_packages_importable() -> None:
    import langchain  # noqa: F401
    import langchain_core  # noqa: F401
    import langgraph  # noqa: F401

    assert _v("langchain")


def test_deepagents_importable() -> None:
    import deepagents  # noqa: F401

    assert _v("deepagents")


def test_version_pins() -> None:
    """版本区间是硬约束：langgraph 一旦 >=1.3.0，create_agent 会坏。"""
    assert _v("langchain") == "1.5.2"
    assert _v("deepagents") == "0.7.46"

    lg = _v("langgraph")
    major, minor, *_ = (int(x) for x in lg.split(".")[:2])
    assert (major, minor) >= (1, 2), f"langgraph {lg} 过低，deepagents 需要 >=1.2.25"
    assert (major, minor) < (1, 3), f"langgraph {lg} 过高，langchain 1.5.2 要求 <1.3.0"

    core = _v("langchain-core")
    cmajor, cminor, *_ = (int(x) for x in core.split(".")[:2])
    assert (cmajor, cminor) >= (1, 9), f"langchain-core {core} 过低，deepagents 需要 >=1.9.1"


def test_agent_factories_present() -> None:
    from deepagents import create_deep_agent  # noqa: F401
    from langchain.agents import create_agent  # noqa: F401

    assert callable(create_agent)
    assert callable(create_deep_agent)
