"""探测 DuckDB 在内存库下的多线程访问方式。

背景：LangGraph 会并行执行同一轮里的多个工具调用，
而 DataEngine 只有一个连接 → 报 "connection is busy with another call"。

候选方案：
  A. 每次查询用 con.cursor()（文档称共享同一数据库实例）
  B. 加锁串行化
"""

import threading

import duckdb

con = duckdb.connect(database=":memory:")
con.execute("CREATE SCHEMA IF NOT EXISTS t")
con.execute("CREATE TABLE t.x AS SELECT * FROM (VALUES (1),(2),(3)) v(a)")

print("--- A: cursor() 是否共享视图/表 ---")
try:
    cur = con.cursor()
    print("  cursor 读到:", cur.execute("SELECT SUM(a) FROM t.x").fetchone())
except Exception as exc:  # noqa: BLE001
    print("  cursor 失败:", type(exc).__name__, exc)

print("\n--- A2: 并发 cursor() ---")
errors: list[str] = []


def worker(n: int) -> None:
    try:
        c = con.cursor()
        for _ in range(50):
            c.execute("SELECT SUM(a) FROM t.x").fetchone()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"w{n}:{type(exc).__name__}:{exc}")


threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
for t in threads:
    t.start()
for t in threads:
    t.join()

print("  errors:", errors[:3], "count:", len(errors))

print("\n--- A3: 并发直接用同一连接（预期失败）---")
errors2: list[str] = []


def worker2(n: int) -> None:
    try:
        for _ in range(50):
            con.execute("SELECT SUM(a) FROM t.x").fetchone()
    except Exception as exc:  # noqa: BLE001
        errors2.append(f"w{n}:{type(exc).__name__}")


threads = [threading.Thread(target=worker2, args=(i,)) for i in range(8)]
for t in threads:
    t.start()
for t in threads:
    t.join()

print("  errors:", errors2[:3], "count:", len(errors2))

print("\n--- B: 新连接能否看到内存库的表 ---")
try:
    con2 = duckdb.connect(database=":memory:")
    print("  ", con2.execute("SELECT COUNT(*) FROM t.x").fetchone())
except Exception as exc:  # noqa: BLE001
    print("  新连接看不到（符合预期）:", type(exc).__name__)

con.close()
con2.close()