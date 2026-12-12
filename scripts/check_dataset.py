#!/usr/bin/env python3
"""数据包核查 —— 用 DuckDB 直接查，验证仿真数据是否可用、脏数据是否埋到位。

这是 `agentctl profile`（P1 数据体检器）的手工前身：
比赛当天真实素材到手后，先跑一遍这个思路，五分钟摸清结构。
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb

DATA = Path("packs/default/data")
BIZ_NOW = "2026-09-16 08:30:00+08"

SRC = {
    "order": DATA / "erp/order.json",
    "shipment": DATA / "erp/shipment.json",
    "gl_entry": DATA / "erp/gl_entry.json",
    "period_close": DATA / "erp/period_close.json",
    "work_order": DATA / "mes/work_order.json",
    "operation": DATA / "mes/operation.json",
    "inspection": DATA / "mes/inspection.json",
    "approval": DATA / "oa/approval.json",
    "todo": DATA / "oa/todo.json",
}


def q(con: duckdb.DuckDBPyConnection, sql: str):
    return con.execute(sql).fetchall()


def p(*args) -> None:
    print(*args)


def section(title: str) -> None:
    p(f"\n{'=' * 60}\n{title}\n{'=' * 60}")


def main() -> None:
    con = duckdb.connect()
    t = {k: f"read_json_auto('{v.as_posix()}')" for k, v in SRC.items()}

    section("1. 行数与字段")
    for k in SRC:
        n = q(con, f"SELECT COUNT(*) FROM {t[k]}")[0][0]
        cols = q(con, f"DESCRIBE SELECT * FROM {t[k]}")
        p(f"  {k:14s} {n:5d} 行   {len(cols)} 列")

    section("2. 订单概览")
    rows = q(
        con,
        f"""SELECT order_no, customer_name, material_name, qty, planned_ship_date, status
            FROM {t['order']} ORDER BY order_date LIMIT 3""",
    )
    for r in rows:
        p("  ", r)

    section("3. 8 月利润（已结账月）")
    rows = q(
        con,
        f"""SELECT account_name, SUM(amount) AS amt
            FROM {t['gl_entry']}
            WHERE period = '2026-08'
            GROUP BY account_name ORDER BY amt DESC""",
    )
    for name, amt in rows:
        p(f"  {name:14s} {amt:>16,.2f}")

    section("4. 7 月 vs 8 月 经营利润")
    rows = q(
        con,
        f"""WITH m AS (
              SELECT period,
                SUM(CASE WHEN account_code='6001' THEN amount ELSE 0 END) AS rev,
                SUM(CASE WHEN account_code='6401' THEN amount ELSE 0 END) AS cost,
                SUM(CASE WHEN account_code IN ('6601','6602','6603','6604')
                         THEN amount ELSE 0 END) AS exp
              FROM {t['gl_entry']}
              GROUP BY period
            )
            SELECT period, rev, cost, exp, rev - cost - exp AS profit
            FROM m WHERE period IN ('2026-07','2026-08') ORDER BY period""",
    )
    prev_profit = None
    for period, rev, cost, exp, profit in rows:
        delta = "" if prev_profit is None else f"  变动 {profit - prev_profit:>+14,.0f}"
        p(f"  {period}  营收 {rev:>12,.0f}  成本 {cost:>12,.0f}  费用 {exp:>11,.0f}"
          f"  利润 {profit:>12,.0f}{delta}")
        prev_profit = profit

    section("5. 审批分级（相对业务时点 2026-09-16 08:30）")
    rows = q(
        con,
        f"""SELECT
              CASE
                WHEN status <> '审批中' THEN '已办结'
                WHEN due_at IS NULL THEN '时限待核实'
                WHEN CAST(due_at AS TIMESTAMPTZ) < TIMESTAMPTZ '{BIZ_NOW}' THEN '已超时'
                WHEN CAST(due_at AS TIMESTAMPTZ) - TIMESTAMPTZ '{BIZ_NOW}'
                     < INTERVAL 4 HOUR THEN '即将超时'
                ELSE '正常'
              END AS lvl, COUNT(*) AS n
            FROM {t['approval']}
            GROUP BY lvl ORDER BY n DESC""",
    )
    for lvl, n in rows:
        p(f"  {lvl:10s} {n:4d}")

    section("6. 跨源一致性：ERP 已出库 × MES 工单状态")
    rows = q(
        con,
        f"""SELECT w.status, COUNT(*) AS n
            FROM {t['shipment']} s
            JOIN {t['work_order']} w USING (order_no)
            WHERE s.status = '已出库'
            GROUP BY w.status ORDER BY n DESC""",
    )
    for status, n in rows:
        p(f"  工单{status:8s} {n:4d}")

    section("7. 脏数据验证")
    n_dup = q(
        con,
        f"""SELECT COUNT(*) FROM (
              SELECT order_no FROM {t['order']} GROUP BY order_no HAVING COUNT(*) > 1
            )""",
    )[0][0]
    p(f"  重复主键          {n_dup} 个 order_no")

    n_null = q(con, f"SELECT COUNT(*) FROM {t['order']} WHERE qty IS NULL")[0][0]
    p(f"  数量为空          {n_null} 行")

    n_orphan = q(
        con,
        f"""SELECT COUNT(*) FROM {t['shipment']} s
            WHERE s.status = '已出库'
              AND s.order_no NOT IN (SELECT order_no FROM {t['work_order']})""",
    )[0][0]
    p(f"  无对应工单        {n_orphan} 行")

    n_conflict = q(
        con,
        f"""SELECT COUNT(*) FROM {t['shipment']} s
            JOIN {t['work_order']} w USING (order_no)
            WHERE s.status = '已出库' AND w.status <> '已完工'""",
    )[0][0]
    p(f"  ERP已出库/MES未完工 {n_conflict} 行")

    n_range = q(
        con,
        f"""SELECT COUNT(*) FROM {t['order']}
            WHERE CAST(order_date AS TIMESTAMPTZ) > TIMESTAMPTZ '{BIZ_NOW}'""",
    )[0][0]
    p(f"  业务时点之后      {n_range} 行")

    section("8. 口径一致性自检（应与《交付与审批办理说明》一致）")
    rows = q(
        con,
        f"""SELECT period, status, COUNT(*) AS n
            FROM {t['period_close']} GROUP BY period, status ORDER BY period""",
    )
    for period, status, _n in rows:
        p(f"  {period}  {status}")

    manifest = DATA / "_manifest.json"
    if manifest.exists():
        m = json.loads(manifest.read_text(encoding="utf-8"))
        section("9. manifest 声明的埋点")
        for e in m["edge_cases"]:
            p(f"  {e['kind']:26s} {len(e['refs']):3d} 条  {e['note']}")

    con.close()


if __name__ == "__main__":
    main()