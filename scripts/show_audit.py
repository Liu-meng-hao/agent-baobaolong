"""查看审计留痕。

题面第 7 条要求「关键推送、确认、写入、拒绝应有记录」。
这个脚本把审计表按事件类型汇总，并列出最近的关键动作。

用法：
    python scripts/show_audit.py [--limit 30] [--event todo.write]
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

DB = Path("var/agent.db")

KEY_EVENTS = (
    "todo.draft",
    "todo.write",
    "todo.idem_hit",
    "todo.reject",
    "permission.denied",
    "report.snapshot",
    "clock.advance",
    "clock.set",
    "ask.fastlane",
    "ask.agent",
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--event", default="")
    args = ap.parse_args()

    if not DB.exists():
        print(f"审计库不存在：{DB}")
        return

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    print("=== 事件汇总 ===")
    rows = conn.execute(
        "SELECT event, COUNT(*) AS n FROM audit_log GROUP BY event ORDER BY n DESC"
    ).fetchall()
    for r in rows:
        flag = "★" if r["event"] in KEY_EVENTS else " "
        print(f"  {flag} {r['event']:24s} {r['n']:4d}")

    where = ""
    params: list = []
    if args.event:
        where = "WHERE event = ?"
        params.append(args.event)

    print(f"\n=== 最近 {args.limit} 条{'（' + args.event + '）' if args.event else ''} ===")
    rows = conn.execute(
        f"""SELECT ts, event, actor, role, decision, tool, detail
            FROM audit_log {where} ORDER BY id DESC LIMIT ?""",
        [*params, args.limit],
    ).fetchall()

    for r in rows:
        detail = (r["detail"] or "")[:80]
        print(
            f"  {r['ts'][:19]}  {r['event']:20s} {r['decision'] or '':10s}"
            f" {r['actor'] or '':8s} {detail}"
        )

    print("\n=== 路由决策 ===")
    rows = conn.execute(
        "SELECT level, COUNT(*) AS n FROM route_decisions GROUP BY level ORDER BY n DESC"
    ).fetchall()
    if not rows:
        print("  （尚无路由记录）")
    for r in rows:
        print(f"  {r['level']:4s} {r['n']:4d}")

    print("\n=== 写入的待办 ===")
    rows = conn.execute(
        "SELECT todo_no, title, owner, due_at, status FROM oa_todos ORDER BY created_at"
    ).fetchall()
    if not rows:
        print("  （尚未写入）")
    for r in rows:
        print(f"  {r['todo_no']}  {r['owner'] or '-':8s} {r['status']:6s} {r['title']}")

    conn.close()


if __name__ == "__main__":
    main()