"""把 LangSmith 里最近一次 Agent run 的**完整调用树**打到终端（只读）。

用法
----
    $env:LANGSMITH_API_KEY="..."
    python scripts\\show_trace_tree.py            # 看最近一次
    python scripts\\show_trace_tree.py --project 项目名

为什么要看树而不是看「最近 N 条」
-------------------------------
`client.list_runs()` 是平铺的，看不出谁调了谁。
子 Agent 在 deepagents 里是 `task` 工具下的嵌套 run，
只有按 parent_run_id 递归才能看清「主 Agent → 子 Agent → 工具」这条链。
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

# 子 Agent 名 —— 这些名字出现在 run 树里，就说明「子 Agent 调用可视化」成立。
# 从 SUBAGENT_SPECS 派生而不是硬编码：换领域包改了子 Agent 名，
# 这里会自动跟上；写死的话改一处漏三处，追踪脚本会静默认不出子 Agent。
try:
    from graph.agent import SUBAGENT_SPECS

    SUBAGENTS = {spec["name"] for spec in SUBAGENT_SPECS} | {"general-purpose"}
except Exception:  # noqa: BLE001 - 追踪脚本不该因为导入失败而跑不起来
    SUBAGENTS = {"general-purpose"}


def main() -> int:
    parser = argparse.ArgumentParser(description="打印 LangSmith 最近一次 run 的调用树")
    parser.add_argument("--project", default=os.environ.get("LANGSMITH_PROJECT", "yubei-agent-base"))
    args = parser.parse_args()

    from langsmith import Client

    client = Client()

    # 只取根节点：LangGraph 的顶层 run 没有普通 parent，
    # 平铺列表里混着大量中间件子节点，先按 is_root 过滤再递归最稳。
    try:
        roots = list(client.list_runs(project_name=args.project, is_root=True, limit=10))
        all_runs = list(client.list_runs(project_name=args.project, limit=100))
    except Exception as exc:  # noqa: BLE001
        print(f"拉取失败：{type(exc).__name__}: {exc}")
        return 1

    if not all_runs:
        print(f"项目 {args.project} 还没有 trace。")
        return 1

    children: dict[str | None, list] = defaultdict(list)
    for r in all_runs:
        parent = getattr(r, "parent_run_id", None)
        children[str(parent) if parent else None].append(r)

    def start(r):
        return getattr(r, "start_time", None) or 0

    if not roots:
        print("服务端没有返回 is_root 节点。")
        return 1

    # 时间倒序取最新那次问答
    root = sorted(roots, key=start, reverse=True)[0]

    print("=" * 70)
    print(f"项目：{args.project}")
    print(f"根节点：{getattr(root, 'name', '?')}  ({getattr(root, 'run_type', '?')})")
    print(f"总 runs：{len(all_runs)}")
    print("=" * 70)

    found_subs: list[str] = []

    def walk(run, depth=0):
        name = getattr(run, "name", "?")
        rtype = getattr(run, "run_type", "?")
        status = getattr(run, "status", "?")
        if name in SUBAGENTS:
            found_subs.append(name)
        # task 工具就是从主 Agent 扇出到子 Agent 的那条边
        is_task = name == "task"
        mark = " ◀ 子 Agent" if name in SUBAGENTS else (" ◀ task 委派" if is_task else "")
        print(f"{'  ' * depth}├─ {name}  [{rtype}/{status}]{mark}")
        for c in sorted(children.get(str(getattr(run, "id", "")), []), key=start):
            walk(c, depth + 1)

    walk(root)

    print("=" * 70)
    if found_subs:
        print(f"✅ 观察到子 Agent：{sorted(set(found_subs))}")
    else:
        print("⚠️ 本次 run 里没有子 Agent 节点（主 Agent 直接调了工具）。")
        print("   换一个必然委派的问法再试，例如「运营、审批、利润三个域各给一句结论」。")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
