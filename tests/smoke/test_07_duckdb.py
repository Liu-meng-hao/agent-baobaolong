"""冒烟 07：DuckDB 免 ETL 直读原始素材。

对应 docs/01 第 9 节第 7 条。

选 DuckDB 的核心理由：`read_json_auto` / `read_xlsx` 能直接查原始文件，
比赛现场不必先写一套 ETL。
"""

from __future__ import annotations

import json

import duckdb


def test_read_json_auto(tmp_path) -> None:
    data = [
        {"order_no": "SO-001", "qty": 10, "status": "已出库"},
        {"order_no": "SO-002", "qty": 5, "status": "未出库"},
        {"order_no": "SO-003", "qty": 7, "status": "已出库"},
    ]
    path = tmp_path / "erp_order.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    con = duckdb.connect()
    glob = path.as_posix()

    count = con.execute(f"SELECT COUNT(*) FROM read_json_auto('{glob}')").fetchone()[0]
    assert count == 3

    total = con.execute(f"SELECT SUM(qty) FROM read_json_auto('{glob}')").fetchone()[0]
    assert total == 22

    shipped = con.execute(
        f"SELECT SUM(qty) FROM read_json_auto('{glob}') WHERE status = '已出库'"
    ).fetchone()[0]
    assert shipped == 17

    con.close()


def test_join_two_sources(tmp_path) -> None:
    """跨源按单号关联——底座最核心的取数动作。"""
    orders = tmp_path / "orders.json"
    orders.write_text(
        json.dumps(
            [{"order_no": "SO-001", "qty": 10}, {"order_no": "SO-002", "qty": 5}],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    wos = tmp_path / "work_orders.json"
    wos.write_text(
        json.dumps([{"order_no": "SO-001", "wo_no": "WO-9", "status": "已完工"}], ensure_ascii=False),
        encoding="utf-8",
    )

    con = duckdb.connect()
    rows = con.execute(
        f"""
        SELECT o.order_no, o.qty, w.wo_no, w.status
        FROM read_json_auto('{orders.as_posix()}') o
        LEFT JOIN read_json_auto('{wos.as_posix()}') w USING (order_no)
        ORDER BY o.order_no
        """
    ).fetchall()
    con.close()

    assert len(rows) == 2
    assert rows[0][2] == "WO-9"
    # 关联不上的必须保留并暴露为空，不能静默丢弃
    assert rows[1][2] is None


def test_duckdb_version_reported() -> None:
    assert duckdb.__version__
