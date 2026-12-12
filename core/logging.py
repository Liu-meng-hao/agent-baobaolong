"""结构化日志。

输出 JSON 行，便于比赛现场 grep 与赛后复盘。
关键事件（路由决策、权限拒绝、口径变更、幂等命中）必须打日志并落审计表。
"""

from __future__ import annotations

import logging
import sys

import structlog

_configured = False


def _ensure_utf8() -> None:
    """强制 stdout/stderr 使用 UTF-8。

    Windows 默认按控制台代码页（常为 cp936）编码，中文日志与 CLI 输出
    在重定向或 UTF-8 终端下会变成乱码。这里统一成 UTF-8。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and getattr(stream, "encoding", "").lower() not in (
                "utf-8",
                "utf8",
            ):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def setup_logging(level: str = "INFO") -> None:
    global _configured
    if _configured:
        return

    _ensure_utf8()

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stderr,
        level=getattr(logging, level.upper(), logging.INFO),
    )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=False),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )
    _configured = True


def get_logger(name: str = "agent") -> structlog.stdlib.BoundLogger:
    setup_logging()
    return structlog.get_logger(name)
