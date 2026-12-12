"""架构守卫：禁止绕过业务时钟。

题面有三重时间语义（统一业务时点 / 可推进演示时钟 / 数据自带时间戳），
一旦有人写了 `datetime.now()`，推进时钟就不会影响结果，验收必挂。

本测试做静态扫描，把这条规则变成可执行的约束。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 只允许时钟自身实现使用系统时间
ALLOWLIST = {Path("core/clock.py")}

SCAN_DIRS = ["core", "api", "cli", "tools", "semantic", "graph", "services", "mcp", "skills"]

FORBIDDEN = [
    (re.compile(r"\bdatetime\.now\("), "datetime.now()"),
    (re.compile(r"\bdatetime\.utcnow\("), "datetime.utcnow()"),
    (re.compile(r"\bdate\.today\("), "date.today()"),
    (re.compile(r"\btime\.time\("), "time.time()"),
]


def _iter_py_files() -> list[Path]:
    files: list[Path] = []
    for name in SCAN_DIRS:
        base = ROOT / name
        if base.is_dir():
            files.extend(p for p in base.rglob("*.py") if "__pycache__" not in p.parts)
    return files


def test_no_wallclock_calls() -> None:
    violations: list[str] = []
    for path in _iter_py_files():
        rel = path.relative_to(ROOT)
        if rel in ALLOWLIST:
            continue
        text = path.read_text(encoding="utf-8")
        for pattern, label in FORBIDDEN:
            for match in pattern.finditer(text):
                line_no = text[: match.start()].count("\n") + 1
                violations.append(f"{rel}:{line_no} 使用了 {label}")

    assert not violations, (
        "业务代码禁止直接取系统时间，请改用 core.clock（BusinessClock）：\n  "
        + "\n  ".join(violations)
    )


def test_scan_actually_finds_files() -> None:
    """防止扫描目录写错导致守卫失效（空扫描等于没守卫）。"""
    assert len(_iter_py_files()) >= 5
