"""Agent 调用可视化导出（只读，不改 Agent 代码）。

产出两个东西，落到 `var/viz/`：

1. `agent_graph.mmd`  —— 主 Agent 的真实 LangGraph 拓扑（mermaid 源码）
2. `agent_arch.html`  —— 协作架构图：主 Agent + 3 个子 Agent 的工具白名单
                         （mermaid 本地渲染，断网可用）

为什么不合成一张图
----------------
deepagents 0.7.46 把子 Agent 交给 `task` 工具在**运行时**临时编译，它们不在
`agent.get_graph()` 的节点里（实测只有 model/tools 等 5 个节点）。
所以「编译期拓扑」与「运行时协作」必须分开画；混成一张等于撒谎。

用法
----
    .\\.venv\\Scripts\\python.exe scripts\\export_agent_graph.py
    .\\.venv\\Scripts\\python.exe scripts\\export_agent_graph.py --open

本脚本不连模型：画图不需要真跑一次推理。
"""

from __future__ import annotations

import argparse
import html
import sys
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "var" / "viz"

# 架构图里 mermaid 用的节点 id 不能带下划线以外的特殊字符。
# 查不到映射时回退 `name.upper()`（daily_analyst → DAILY_ANALYST），
# 这样换包改了子 Agent 名也不用回来改这张表。
_CLASS_NAMES = {
    "ops_analyst": "OPS",
    "approval_analyst": "APPR",
    "profit_analyst": "PROF",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="导出 Agent 图与架构图（只读）")
    parser.add_argument("--open", action="store_true", help="导出后自动打开 HTML")
    args = parser.parse_args()

    from graph.agent import SUBAGENT_SPECS, build_agent

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # ---------- 1. 主 Agent 的真实拓扑 ----------
    # 用空工具集编译：只为拿图结构。build_agent 自己会造 LLM，
    # 编译期不触发任何推理，所以不需要网络。
    agent = build_agent([], with_subagents=True)
    mermaid_text = agent.get_graph().draw_mermaid()
    (OUT_DIR / "agent_graph.mmd").write_text(mermaid_text, encoding="utf-8")

    nodes = list(agent.get_graph().nodes)
    real_nodes = [n for n in nodes if n not in {"__start__", "__end__"}]
    sub_in_graph = any(spec["name"] in nodes for spec in SUBAGENT_SPECS)

    # ---------- 2. 协作架构图 ----------
    arch_html = _render_arch(SUBAGENT_SPECS, real_nodes, mermaid_text)
    (OUT_DIR / "agent_arch.html").write_text(arch_html, encoding="utf-8")

    print("=" * 62)
    print("Agent 可视化导出完成")
    print("=" * 62)
    print(f"  运行图真实节点     : {real_nodes}")
    print(f"  子 Agent 在图中吗   : {'是（异常，与预期不符）' if sub_in_graph else '否（符合预期）'}")
    print(f"  → {OUT_DIR / 'agent_graph.mmd'}")
    print(f"  → {OUT_DIR / 'agent_arch.html'}")
    print("-" * 62)
    print("  子 Agent 只在 task 工具运行时被临时编译，静态图永远不会出现它们。")
    print("  要看真实调用链，用运行时追踪（LangSmith / Langfuse）。")
    print("  详见 docs/13-Agent可视化接入说明.md")
    print("=" * 62)

    if args.open:
        webbrowser.open((OUT_DIR / "agent_arch.html").as_uri())
    return 0


def _render_arch(subagents: list[dict], nodes: list[str], mermaid_text: str) -> str:
    """生成架构图 HTML。mermaid 用本地 /static/mermaid.min.js。"""
    esc = html.escape

    sub_edges: list[str] = []
    for spec in subagents:
        sid = _CLASS_NAMES.get(spec["name"], spec["name"].upper())
        desc = spec["description"]
        tool_list = " / ".join(esc(t) for t in spec["tools"])
        sub_edges.append(
            f'    MAIN -->|task| {sid}["{esc(spec["name"])}<br/>{esc(desc)}"]'
        )
        sub_edges.append(f'    {sid} --> {sid}_T["{tool_list}"]')
        sub_edges.append(f"    class {sid} subcls;")
        sub_edges.append(f"    class {sid}_T toolcls;")
    sub_block = "\n".join(sub_edges)

    # 注意：mermaid 把 {{ }}、[ ] 当语法，节点标签里的花括号会解析失败，
    # 所以所有动态文本都做了 HTML 转义，且不用花括号包裹。
    mermaid_src = "\n".join(
        [
            "flowchart TD",
            '    USER(("用户提问")) --> ROUTER{"L0/L1 快车道<br/>关键词 + 日期槽位"}',
            '    ROUTER -->|命中| FAST["确定性工具<br/>零 LLM · invoke"]',
            '    ROUTER -->|未命中| MAIN["Main Agent · deepagents"]',
            '    MAIN --> MODEL["model 节点"]',
            '    MAIN --> TOOLS["tools 节点"]',
            sub_block,
            "    classDef subcls fill:#eef4ff,stroke:#7aa2f7,stroke-width:2px;",
            "    classDef toolcls fill:#f8f9fb,stroke:#c9ced6,stroke-dasharray:3 3;",
            "    classDef maincls fill:#ffffff,stroke:#333,stroke-width:2px;",
            "    class MAIN maincls;",
        ]
    )

    node_list = " · ".join(esc(n) for n in nodes)

    return """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>Agent 调用架构</title>
<style>
  body{margin:0;padding:24px;font:14px/1.6 system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
       background:#f6f7f9;color:#222}
  h1{font-size:18px;margin:0 0 4px}
  .sub{color:#666;font-size:12px}
  .card{background:#fff;border:1px solid #e3e6ea;border-radius:10px;padding:16px;margin-bottom:16px}
  .warn{background:#fff8e6;border-color:#f0d9a0}
  .warn b{color:#8a5b00}
  pre{background:#0f172a;color:#e2e8f0;padding:12px;border-radius:8px;overflow:auto;font-size:12px}
</style></head>
<body>
<h1>Agent 调用架构</h1>
<div class="sub">主 Agent 由 deepagents 构建；三个子 Agent 通过 <code>task</code> 工具按需调用，各持工具白名单。</div>

<div class="card"><pre class="mermaid" id="arch">__MERMAID__</pre></div>

<div class="card warn">
  <b>为什么子 Agent 是手绘的，不是从 LangGraph 导出的</b>
  <p class="sub" style="margin:6px 0 0">
    <code>agent.get_graph()</code> 的真实节点只有：<code>__NODES__</code>。
    子 Agent <b>不在其中</b>——deepagents 0.7.46 在 <code>task</code> 工具运行时才临时编译它们，跑完即丢。
    因此「主 Agent → 子 Agent」只能画成架构图；真实调用链要看运行时追踪（LangSmith / Langfuse）。
  </p>
</div>

<div class="card">
  <div class="sub" style="margin:0 0 8px">主 Agent 的真实 LangGraph 拓扑（mermaid 源码，来自 get_graph）</div>
  <pre><code>__MMD__</code></pre>
</div>

<script src="/static/mermaid.min.js"></script>
<script>
  mermaid.initialize({startOnLoad:true, theme:"default", securityLevel:"loose", flowchart:{htmlLabels:true}});
</script>
</body></html>
""".replace("__MERMAID__", mermaid_src).replace("__NODES__", node_list).replace("__MMD__", esc(mermaid_text))


if __name__ == "__main__":
    raise SystemExit(main())
