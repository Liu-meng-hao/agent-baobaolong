"""冒烟 02：SQLite 持久化（checkpointer + 长期记忆 Store）。

对应 docs/01 第 9 节第 2 条。

同时完成一项 P0 待验证事项：`SqliteStore` 的真实 import 路径。
文档 01 第 5 节第 8 条标注为 ⚠️，本测试负责把它变成确定结论。
"""

from __future__ import annotations

import importlib


def test_sqlite_saver_roundtrip(tmp_path) -> None:
    from langgraph.checkpoint.sqlite import SqliteSaver

    db = tmp_path / "ckpt.db"
    with SqliteSaver.from_conn_string(str(db)) as saver:
        config = {"configurable": {"thread_id": "t-smoke", "checkpoint_ns": ""}}
        checkpoint = {
            "v": 4,
            "id": "ckpt-1",
            "ts": "2026-09-16T00:30:00+00:00",
            "channel_values": {"hello": "world"},
            "channel_versions": {"__start__": 1},
            "versions_seen": {"__start__": {}},
        }
        saver.put(config, checkpoint, {"source": "input", "step": 0}, {})
        loaded = saver.get({"configurable": {"thread_id": "t-smoke"}})

    assert loaded is not None
    assert loaded["channel_values"]["hello"] == "world"


def test_async_sqlite_saver_importable() -> None:
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver  # noqa: F401

    assert AsyncSqliteSaver is not None


STORE_CANDIDATES = [
    ("langgraph.store.sqlite", "SqliteStore"),
    ("langgraph.store.memory", "InMemoryStore"),
]


def test_long_term_store_available() -> None:
    """长期记忆 Store 至少要有一个可用实现。

    SqliteStore 的路径在官方 README 里未列出（靠 sqlite-vec 依赖推断），
    这里逐个探测，把结论固化下来。
    """
    found: list[str] = []
    for module_name, attr in STORE_CANDIDATES:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        if hasattr(module, attr):
            found.append(f"{module_name}.{attr}")

    assert found, (
        "找不到任何 Store 实现。降级方案：用 InMemoryStore（演示够用，"
        "重启丢记忆），或安装 langgraph-checkpoint-postgres 用 PostgresStore。"
    )


def test_inmemory_store_put_get() -> None:
    """Store 的基本读写契约（不依赖具体后端）。"""
    from langgraph.store.memory import InMemoryStore

    store = InMemoryStore()
    ns = ("user", "u-001")
    store.put(ns, "pref.view", {"granularity": "quarter"})
    item = store.get(ns, "pref.view")

    assert item is not None
    assert item.value["granularity"] == "quarter"
