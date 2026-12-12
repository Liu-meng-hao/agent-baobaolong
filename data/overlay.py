"""写入层叠加视图：把补报/审核结论叠到只读源视图上。

为什么需要这一层
---------------
题面要求「补报 12 月 2 日」且「审核后进入统一周报」，但素材 xlsx 是**只读**的
（改了它，现场就不认「原始数据未动」这件事）。两边必须同时成立，所以：

    mes_产线日报与应报日历（原视图，读 xlsx）
                │  attach_daily_overlay()
                ▼
    源层表（首次叠加时物化 260 行）+ 写入层表（daily_reports）
                │
                ▼
    同名视图：源层排除被写入层覆盖的业务键，再 UNION ALL 写入层

这样报表、指标、明细查询**一行都不用改**——它们读的仍是那个视图名，
拿到的却是「源数据 + 本队补报/审核」的最新形态。

三个刻意的取舍
-------------
1. **没有写入记录就不叠加**：写入层为空时完全不碰视图，基线报表（8/10）保持原样。
2. **写入层整键覆盖**：同 (date, line_id) 以写入层为准。审核源里的待审日报时，
   写入层会先复制一条再改状态，报表看到的自然是新状态，源文件仍原封不动。
3. **只在首次叠加时物化源层**：重复调用不会把写入层复制进源层，避免同一条日报出现两次。
"""

from __future__ import annotations

from typing import Any

from core.logging import get_logger

log = get_logger("data.overlay")

BASE_VIEW = "mes_产线日报与应报日历"
SOURCE_TABLE = "mes_日报源层"
WRITE_TABLE = "mes_日报写入层"

#: 写入层允许出现的列（与源视图同名，便于整键覆盖）
COLUMN_CAST = {
    "date": "DATE",
    "planned_qty": "BIGINT",
    "completed_qty": "BIGINT",
    "inspected_qty": "BIGINT",
    "qualified_qty": "BIGINT",
}


def attach_daily_overlay(engine: Any, storage: Any, *, view: str = BASE_VIEW) -> int:
    """把写入层叠加到 `view` 上，返回叠加的行数（0 表示没动）。

    调用方：`services/session.open_session()`、CLI 的报表/追问命令。
    写入层为空时直接返回 0——没有任何补报时，引擎行为与原来完全一致。
    """
    rows = storage.list_daily_reports(limit=10000)
    if not rows or view not in engine.views:
        return 0

    columns = engine.columns(view)
    names = [name for name, _type in columns]

    with engine.transaction() as conn:
        # 源层只物化一次：已存在说明这轮已经叠加过，再复制会把写入层也复制进去
        exists = conn.execute(
            "SELECT COUNT(*) FROM duckdb_tables() WHERE table_name = ?", [SOURCE_TABLE]
        ).fetchone()[0]
        if not exists:
            conn.execute(f"CREATE TABLE {SOURCE_TABLE} AS SELECT * FROM {view}")

        conn.execute(f"DROP TABLE IF EXISTS {WRITE_TABLE}")
        conn.execute(f"CREATE TABLE {WRITE_TABLE} AS SELECT * FROM {SOURCE_TABLE} LIMIT 0")

        payload = [
            tuple(row.get(name) for name in names) for row in rows
        ]
        placeholders = ", ".join(
            f"CAST(? AS {COLUMN_CAST[name]})" if name in COLUMN_CAST else "?"
            for name in names
        )
        conn.executemany(
            f"INSERT INTO {WRITE_TABLE} ({', '.join(names)}) VALUES ({placeholders})",
            payload,
        )

        conn.execute(
            f"CREATE OR REPLACE VIEW {view} AS "
            f"SELECT b.* FROM {SOURCE_TABLE} AS b "
            f"WHERE NOT EXISTS ("
            f"  SELECT 1 FROM {WRITE_TABLE} AS p "
            f"  WHERE p.date = b.date AND p.line_id = b.line_id) "
            f"UNION ALL SELECT * FROM {WRITE_TABLE}"
        )

    log.info("overlay.attached", view=view, rows=len(rows))
    return len(rows)
