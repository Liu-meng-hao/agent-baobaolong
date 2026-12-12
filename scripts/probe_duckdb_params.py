"""探测 DuckDB 的参数绑定能力。

编译器要用命名参数注入权限过滤与业务时点，因此必须先确认：
1. 命名参数（$name）是否支持 —— 支持则模板可读性最好；
2. 位置参数（?）是否支持 —— 保底方案；
3. 能否在同一个查询里混用。
"""

import duckdb

c = duckdb.connect()

print("duckdb version:", duckdb.__version__)

tests = [
    ("named $a", "SELECT $a + $b", {"a": 1, "b": 2}),
    ("positional ?", "SELECT ? + ?", [3, 4]),
    ("named :x", "SELECT :x", {"x": 9}),
]

for label, sql, params in tests:
    try:
        print(f"  {label:14s} -> {c.execute(sql, params).fetchone()}")
    except Exception as exc:  # noqa: BLE001
        print(f"  {label:14s} -> FAILED: {type(exc).__name__}: {exc}")

# 命名参数在 WHERE / INTERVAL 中的可用性
try:
    sql = """
        SELECT COUNT(*) FROM (VALUES (1),(2),(3)) t(x)
        WHERE x > $lo
    """
    print("  where $lo    ->", c.execute(sql, {"lo": 1}).fetchone())
except Exception as exc:  # noqa: BLE001
    print("  where $lo    -> FAILED:", exc)

try:
    sql = "SELECT $a + ? "
    print("  mixed        ->", c.execute(sql, {"a": 10}).fetchone())
except Exception as exc:  # noqa: BLE001
    print("  mixed        -> FAILED:", exc)

# 重复引用同一命名参数
try:
    sql = "SELECT $d::TIMESTAMPTZ = $d::TIMESTAMPTZ"
    print("  reuse        ->", c.execute(sql, {"d": "2026-09-16 08:30:00+08"}).fetchone())
except Exception as exc:  # noqa: BLE001
    print("  reuse        -> FAILED:", exc)

c.close()