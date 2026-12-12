"""从 LangSmith 的 trace 提炼「子 Agent 委派情况」报告（只读，不改业务代码）。

产出
----
    reports/agent_trace.md    人读报告（表格 + 口径说明）
    var/agent_trace.json      同名旁路 JSON（与 services/bench.py 的约定一致）

与 bench.md 的分工
------------------
`var/bench.md` 回答「快多少」；本报告回答「**Agent 把活派给了谁、派了几次、每次用了哪些工具**」。
前者是性能证据，后者是架构证据——两者都是答辩材料，但看的是不同问题。

用法
----
    $env:LANGSMITH_API_KEY="..."          # 必需
    python scripts\\report_agent_trace.py
    python scripts\\report_agent_trace.py --project yubei-agent-base --sessions 10

没有 key 时的行为
----------------
直接退出码 2 + 一句人话，不写半成品报告——避免生成一份"看起来有结论但其实是空"的文件。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent

# 三个业务子 Agent（deepagents 的 general-purpose 是隐式追加的，单独统计）
SUBAGENTS = {
    "ops_analyst": ("运营与交付", "query_metrics / report_ops_daily / describe_metric / list_metrics"),
    "approval_analyst": ("审批与时限", "query_metrics / report_approval_daily / describe_metric"),
    "profit_analyst": ("财务与利润", "query_metrics / report_profit_monthly / describe_metric / list_closed_periods"),
}
IMPLICIT = "general-purpose"


def _name(run) -> str:
    return getattr(run, "name", "") or ""


def _secs(run) -> float | None:
    start, end = getattr(run, "start_time", None), getattr(run, "end_time", None)
    if start and end:
        return round((end - start).total_seconds(), 2)
    return None


def _load_session(client, project: str, trace_id: str) -> dict:
    rows = list(client.list_runs(project_name=project, trace_id=trace_id))
    by_parent: dict[str, list] = defaultdict(list)
    for r in rows:
        p = getattr(r, "parent_run_id", None)
        if p:
            by_parent[str(p)].append(r)

    root = next((r for r in rows if not getattr(r, "parent_run_id", None)), rows[0] if rows else None)

    # task 工具的直接子节点 = 被委派的子 Agent 名
    task_runs = [r for r in rows if _name(r) == "task"]

    def collect_tools(node_id: str) -> dict[str, int]:
        """递归收集子树里所有 run_type == tool 的节点。

        注意：工具节点不在子 Agent 的直接子节点下，而是藏了两层
        （`tools` → `FilesystemMiddleware.wrap_tool_call` → 真正的 tool）。
        只往下找两层会漏掉全部工具调用——这是第一版报告工具列全空的根因。
        """
        counts: dict[str, int] = defaultdict(int)
        for child in by_parent.get(node_id, []):
            if getattr(child, "run_type", "") == "tool":
                counts[_name(child)] += 1
            # 只递归 chain，避免把同名的 tool 自身再展开一次
            if getattr(child, "run_type", "") != "tool":
                for k, v in collect_tools(str(getattr(child, "id", ""))).items():
                    counts[k] += v
        return dict(counts)

    delegated: list[dict] = []
    for t in task_runs:
        for child in by_parent.get(str(getattr(t, "id", "")), []):
            if getattr(child, "run_type", "") == "tool":
                continue
            delegated.append(
                {
                    "subagent": _name(child),
                    "seconds": _secs(child),
                    "tools": collect_tools(str(getattr(child, "id", ""))),
                }
            )

    question = ""
    inputs = getattr(root, "inputs", None) or {}
    msgs = inputs.get("messages") if isinstance(inputs, dict) else None
    if msgs:
        last = msgs[-1] if isinstance(msgs, list) else msgs
        if isinstance(last, dict):
            question = str(last.get("content", ""))[:80]
        else:
            question = str(getattr(last, "content", ""))[:80]

    return {
        "trace_id": trace_id,
        "started_at": str(getattr(root, "start_time", "")),
        "seconds": _secs(root),
        "nodes": len(rows),
        "question": question,
        "lane": "agent" if _name(root) == "LangGraph" else "fastlane",
        "delegated": delegated,
        "llm_calls": sum(1 for r in rows if getattr(r, "run_type", "") == "llm"),
        "total_tools": sum(1 for r in rows if getattr(r, "run_type", "") == "tool"),
    }


def render_markdown(sessions: list[dict], project: str) -> str:
    L: list[str] = []
    L.append("# Agent 调用可视化报告（子 Agent 委派）")
    L.append("")
    L.append(f"> 数据来源：LangSmith 项目 `{project}` · 生成时间 {datetime.now():%Y-%m-%d %H:%M}")
    L.append("> 本报告**只读** trace，不重跑业务、不包含报表数字。")
    L.append("")
    L.append("---")
    L.append("")
    L.append("## 一、结论")
    L.append("")

    agent_sessions = [s for s in sessions if s.get("lane") == "agent"]
    fast_sessions = [s for s in sessions if s.get("lane") == "fastlane"]
    delegated_sessions = [s for s in sessions if s["delegated"]]
    total_delegations = sum(len(s["delegated"]) for s in sessions)
    seen: dict[str, int] = defaultdict(int)
    for s in sessions:
        for d in s["delegated"]:
            seen[d["subagent"]] += 1

    L.append(f"- 统计会话 **{len(sessions)}** 次：Agent 车道 **{len(agent_sessions)}** 次，"
             f"快车道 **{len(fast_sessions)}** 次（零 LLM，仅 1 个报表节点，天然不可能委派）。")
    L.append(f"- 累计委派 **{total_delegations}** 次"
             + (f"：{dict(seen)}" if seen else "。"))
    if not seen:
        L.append("- **未观察到委派**：说明现有问法都落在主 Agent 直调工具上。"
                 "这不是故障——委派与否取决于问题是否跨域。")
    else:
        missing = [k for k in SUBAGENTS if k not in seen]
        if missing:
            L.append(f"- 本次未出现：{missing}（未出现不代表不会被调用，取决于问题域）。")
        else:
            L.append("- **三个业务子 Agent 全部被观察到**，工具白名单隔离在运行时同样成立。")
    L.append("")
    L.append("---")
    L.append("")
    L.append("## 二、逐次会话")
    L.append("")
    L.append("| # | 车道 | 提问 | 节点数 | LLM 调用 | 工具调用 | 耗时 | 子 Agent 委派 |")
    L.append("|---|---|---|---|---|---|---|---|")
    for i, s in enumerate(sessions, 1):
        subs = "、".join(d["subagent"] for d in s["delegated"]) or "—"
        q = (s["question"] or "—").replace("|", "／")
        lane = "Agent" if s.get("lane") == "agent" else "快车道"
        L.append(
            f"| {i} | {lane} | {q} | {s['nodes']} | {s['llm_calls']} | {s['total_tools']} | "
            f"{s['seconds']}s | {subs} |"
        )
    L.append("")
    L.append("> 快车道行没有提问文本：它是 `services/asker.py` 直接 `invoke()` 报表工具产生的，"
             "不经过 `create_deep_agent`，因此没有 messages 入参——这本身也印证了两条车道是分开的。")
    L.append("")
    L.append("---")
    L.append("")
    L.append("## 三、委派明细")
    L.append("")
    if not delegated_sessions:
        L.append("> 本次统计周期内没有委派记录。")
    else:
        L.append("| 会话 | 子 Agent | 域 | 耗时 | 实际调用工具 |")
        L.append("|---|---|---|---|---|")
        for i, s in enumerate(sessions, 1):
            for d in s["delegated"]:
                domain, _ = SUBAGENTS.get(d["subagent"], ("（隐式追加）", ""))
                tools = " / ".join(f"{k}×{v}" if v > 1 else k for k, v in sorted(d["tools"].items()))
                L.append(f"| {i} | `{d['subagent']}` | {domain} | {d['seconds']}s | {tools or '—'} |")
    L.append("")
    L.append("---")
    L.append("")
    L.append("## 四、工具白名单对照（设计 vs 实测）")
    L.append("")
    L.append("| 子 Agent | 域 | 设计白名单 | 本次实测出现过 | 是否越界 |")
    L.append("|---|---|---|---|---|")
    for name, (domain, designed) in SUBAGENTS.items():
        used: set[str] = set()
        for s in sessions:
            for d in s["delegated"]:
                if d["subagent"] == name:
                    used.update(d["tools"])
        allowed = {t.strip() for t in designed.split("/")}
        escape = sorted(used - allowed)
        L.append(
            f"| `{name}` | {domain} | {designed} | "
            f"{' / '.join(sorted(used)) or '—'} | {'⚠️ ' + str(escape) if escape else '✅ 无'} |"
        )
    L.append("")
    L.append("> 越界列只有两种可能：白名单本身放宽了，或 `query_metrics` 在多个域共用。"
             "本项目的设计就是三域共用 `query_metrics`，所以它出现在任何一路都不算越界。")
    L.append("")
    L.append("---")
    L.append("")
    L.append("## 五、口径说明（这张表是怎么算出来的）")
    L.append("")
    L.append("1. **子 Agent 不是静态图节点**：deepagents 0.7.46 在 `task` 工具运行时才临时编译子 Agent，"
             "所以它只存在于 trace 里（见 `docs/13`）。")
    L.append("2. **委派判定**：`task` 工具的直接子 run 即被委派的子 Agent；"
             "若子 Agent 未出现，说明主 Agent 直接调了工具。")
    L.append("3. **工具计数**：按子 Agent 子树内 `run_type == tool` 的节点计，"
             "同一工具调多次计多次，表中写作 `工具×次数`。")
    L.append("4. **不重跑业务**：本报告只读服务端已有 trace；耗时含模型推理与工具往返，"
             "不是快车道那 1–2 秒的一类数据。")
    L.append("5. **不替代 bench**：`var/bench.md` 仍是对照计时的唯一来源，本报告只做架构证据。")
    return "\n".join(L)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成子 Agent 委派报告")
    parser.add_argument("--project", default=os.environ.get("LANGSMITH_PROJECT", "yubei-agent-base"))
    parser.add_argument("--sessions", type=int, default=10, help="统计最近多少次会话")
    parser.add_argument("--out", default="reports/agent_trace.md")
    args = parser.parse_args()

    if not os.environ.get("LANGSMITH_API_KEY"):
        print("❌ 未设置 LANGSMITH_API_KEY，无法拉取 trace。")
        print("   PowerShell: $env:LANGSMITH_API_KEY=\"lsv2_pt_...\"")
        return 2

    from langsmith import Client

    client = Client()
    try:
        roots = list(client.list_runs(project_name=args.project, is_root=True, limit=args.sessions))
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 拉取根节点失败：{type(exc).__name__}: {exc}")
        return 1

    if not roots:
        print(f"❌ 项目 {args.project} 还没有可统计的会话。")
        return 2

    roots = sorted(roots, key=lambda r: getattr(r, "start_time", None) or 0, reverse=True)
    sessions: list[dict] = []
    for r in roots:
        tid = str(getattr(r, "trace_id", getattr(r, "id", "")))
        try:
            sessions.append(_load_session(client, args.project, tid))
        except Exception as exc:  # noqa: BLE001 - 单条失败不该中断整份报告
            print(f"  ! 跳过 {tid}: {exc}")

    md = render_markdown(sessions, args.project)
    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")

    side = ROOT / "var" / "agent_trace.json"
    side.parent.mkdir(parents=True, exist_ok=True)
    side.write_text(
        json.dumps(
            {"project": args.project, "generated_at": datetime.now().isoformat(), "sessions": sessions},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    delegated = sum(1 for s in sessions if s["delegated"])
    print("=" * 62)
    print(f"已生成 {out.relative_to(ROOT)}（{len(sessions)} 次会话，{delegated} 次含委派）")
    print(f"旁路数据 {side.relative_to(ROOT)}")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
