"""列出项目里最近所有根节点，并标注每个根节点是否包含子 Agent 委派（只读）。

用法
----
    python scripts\\list_trace_sessions.py [--project yubei-agent-base] [--limit 5]
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 子 Agent 名从 SUBAGENT_SPECS 派生（理由见 show_trace_tree.py）
try:
    from graph.agent import SUBAGENT_SPECS

    SUBAGENTS = {spec["name"] for spec in SUBAGENT_SPECS} | {"general-purpose"}
except Exception:  # noqa: BLE001
    SUBAGENTS = {"general-purpose"}


def main() -> int:
    parser = argparse.ArgumentParser(description="列出最近根节点及其子 Agent 委派情况")
    parser.add_argument("--project", default=os.environ.get("LANGSMITH_PROJECT", "yubei-agent-base"))
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()

    from langsmith import Client

    client = Client()

    try:
        roots = list(client.list_runs(project_name=args.project, is_root=True, limit=args.limit))
    except Exception as exc:  # noqa: BLE001
        print(f"拉取根节点失败：{type(exc).__name__}: {exc}")
        return 1

    if not roots:
        print("没有根节点。")
        return 1

    roots = sorted(roots, key=lambda r: getattr(r, "start_time", None) or 0, reverse=True)
    print(f"项目 {args.project} 最近 {len(roots)} 个根节点：\n")

    for idx, root in enumerate(roots, 1):
        root_id = str(getattr(root, "id", ""))
        # 拉这个根节点下的全部子 run
        try:
            children = list(
                client.list_runs(project_name=args.project, trace_id=getattr(root, "trace_id", root_id))
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[{idx}] {getattr(root, 'name', '?')} 拉子节点失败：{exc}")
            continue

        by_parent: dict[str, list] = defaultdict(list)
        for c in children:
            p = getattr(c, "parent_run_id", None)
            if p:
                by_parent[str(p)].append(c)

        found_subs: list[str] = []
        task_children: list[str] = []

        def walk(run, _bp=by_parent, _s=found_subs, _t=task_children):
            name = getattr(run, "name", "?")
            if name in SUBAGENTS:
                _s.append(name)
            if name == "task":
                for c in _bp.get(str(getattr(run, "id", "")), []):
                    _t.append(getattr(c, "name", "?"))
            for c in _bp.get(str(getattr(run, "id", "")), []):
                walk(c)

        walk(root)

        started = getattr(root, "start_time", None)
        print(f"[{idx}] {getattr(root, 'name', '?')}  {started}")
        print(f"     trace_id={getattr(root, 'trace_id', root_id)}  节点数={len(children) + 1}")
        if found_subs or task_children:
            print(f"     ✅ 子 Agent: {sorted(set(found_subs))}")
            print(f"     ✅ task 下的 run: {sorted(set(task_children))}")
        else:
            print("     — 无子 Agent 委派")
        print()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
