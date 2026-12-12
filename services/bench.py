"""同任务对照计时：人工 vs 智能体。

题面提交物 3 要求：
  在同一初始素材下，对照人工与智能体完成「查询及创建、回查 OA 跟进」的
  **耗时、入口数量和结果**；两边均计入必要的核对、确认。可并入说明。

三条设计原则
------------
1. **入口数量要可数**：智能体侧统计工具调用次数 + 页面/命令行动作数；
   人工侧按「需要打开几个系统、几次查询」计数。
2. **核对与确认都计入**：智能体侧的人工确认（HITL）算人工成本；
   人工侧的双系统核对算查询成本。
3. **可复现**：智能体侧自动计时；人工侧由操作者录入实测秒数
   （比赛现场是真人操作，不能编）。

输出一段 Markdown 表格，可直接贴进提交物。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.clock import build_clock
from core.config import get_settings
from services.asker import answer_question
from services.session import open_session

# 对照任务：题面明确要求「查询 + 创建/回查跟进」
TASKS: list[dict[str, str]] = [
    {
        "id": "q1",
        "name": "查昨日发货情况（计划 vs 实发 vs 待核实）",
        "agent_question": "昨天的发货情况",
        "human_note": "需同时查 ERP 出库、MES 工单、对差异单逐条核对",
        "human_entries": "3 个系统入口 + 2 次口径核对",
    },
    {
        "id": "q2",
        "name": "查审批超时与即将超时（按业务时点分级）",
        "agent_question": "审批积压怎么样，哪些快超时了",
        "human_note": "需按办理期限逐张比对当前时间，缺期限的单要单列",
        "human_entries": "1 个系统入口 + 逐张核对",
    },
    {
        "id": "q3",
        "name": "查最近已结账月利润及变动归因",
        "agent_question": "8月利润为什么比7月少这么多",
        "human_note": "需导出两月科目余额、手工做差、再回溯到凭证",
        "human_entries": "2 个报表导出 + 手工计算",
    },
    {
        "id": "w1",
        "name": "创建 OA 跟进待办并回查编号",
        "agent_question": "把 SO-202609-0201 的发货差异核实跟进派给张建国，9月18日前回复",
        "human_note": "需在 OA 手工填单，再回列表找编号",
        "human_entries": "2 个系统入口 + 人工确认",
    },
]


@dataclass
class TaskResult:
    id: str
    name: str
    agent_seconds: float = 0.0
    agent_entries: int = 0          # 工具调用 + 人工确认
    agent_human_confirm: int = 0    # 其中需要人点的
    agent_ok: bool = False
    agent_output: str = ""
    human_seconds: float | None = None
    human_entries: str = ""
    human_note: str = ""
    error: str | None = None


def run_agent_side(*, with_agent: bool = True) -> list[TaskResult]:
    settings = get_settings()
    clock = build_clock(settings.business_now)
    session = open_session(role_id="manager", settings=settings, clock=clock)
    results: list[TaskResult] = []

    try:
        for task in TASKS:
            res = TaskResult(id=task["id"], name=task["name"], human_entries=task["human_entries"],
                             human_note=task["human_note"])
            started = time.perf_counter()
            try:
                ans = answer_question(session, task["agent_question"], with_agent=with_agent)
                res.agent_ok = ans.ok
                res.agent_entries = len(ans.tool_calls) or 1
                # 写动作需要人工确认，这一步算人工成本
                if ans.intent == "write_todo" or "待办" in ans.question:
                    res.agent_entries += 1
                    res.agent_human_confirm = 1
                res.agent_output = (ans.text or "")[:180]
                if ans.error:
                    res.error = ans.error
            except Exception as exc:  # noqa: BLE001 - 对照记录不应因单条失败中断
                res.error = f"{type(exc).__name__}: {exc}"
            res.agent_seconds = round(time.perf_counter() - started, 2)
            results.append(res)
    finally:
        session.close()

    return results


def render_markdown(results: list[TaskResult], *, note: str = "") -> str:
    lines: list[str] = []
    lines.append("## 同任务对照记录（人工 vs 智能体）")
    lines.append("")
    if note:
        lines.append(f"> {note}")
        lines.append("")
    lines.append("| # | 任务 | 人工耗时 | 人工入口 | 智能体耗时 | 智能体入口 | 结果 |")
    lines.append("|---|---|---|---|---|---|---|")

    total_human = 0.0
    total_agent = 0.0
    for r in results:
        human = "待录入" if r.human_seconds is None else f"{r.human_seconds:.0f}s"
        if r.human_seconds:
            total_human += r.human_seconds
        total_agent += r.agent_seconds
        status = "通过" if r.agent_ok else f"失败（{r.error or '未知'}）"
        lines.append(
            f"| {r.id} | {r.name} | {human} | {r.human_entries} | "
            f"{r.agent_seconds:.1f}s | {r.agent_entries} 次"
            f"{'（含人工确认 1 次）' if r.agent_human_confirm else ''} | {status} |"
        )

    lines.append("")
    lines.append(f"**合计**：智能体 {total_agent:.1f}s"
                 + (f"；人工 {total_human:.0f}s" if total_human else "；人工耗时待现场实测录入"))
    lines.append("")
    lines.append("### 口径说明")
    lines.append("")
    lines.append("- **智能体入口**按「工具调用次数」计；涉及写入的任务额外计 1 次**人工确认**"
                 "（写动作必须由人授权，这一步不能算作自动化）。")
    lines.append("- **人工入口**按「需要打开的系统 + 必须做的核对」计，"
                 "跨系统核对（如 ERP 与 MES 比对）计入。")
    lines.append("- 智能体耗时含模型推理与工具往返；人工耗时由现场实测填入。")
    lines.append("- 两侧均**不省略**必要的核对与确认步骤，避免「用少做换来更快」的失真对比。")
    lines.append("")
    lines.append("### 各任务人工口径")
    lines.append("")
    for r in results:
        lines.append(f"- **{r.id} {r.name}**：{r.human_note}（{r.human_entries}）")
    return "\n".join(lines)


def save(results: list[TaskResult], out: Path, *, note: str = "") -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    md = render_markdown(results, note=note)
    out.write_text(md, encoding="utf-8")

    side = out.with_suffix(".json")
    side.write_text(
        json.dumps(
            {
                "generated_at": build_clock(get_settings().business_now).timestamp(),
                "tasks": [r.__dict__ for r in results],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return out


def parse_human_times(spec: str) -> dict[str, float]:
    """解析人工耗时录入：`q1=180,q2=95,w1=240`。"""
    out: dict[str, float] = {}
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        key, _, value = chunk.partition("=")
        try:
            out[key.strip()] = float(value.strip())
        except ValueError:
            continue
    return out


def apply_human_times(results: list[TaskResult], times: dict[str, float]) -> None:
    for r in results:
        if r.id in times:
            r.human_seconds = times[r.id]


def summary_dict(results: list[TaskResult]) -> dict[str, Any]:
    return {
        "tasks": len(results),
        "agent_total_seconds": round(sum(r.agent_seconds for r in results), 2),
        "agent_entries_total": sum(r.agent_entries for r in results),
        "agent_human_confirm_total": sum(r.agent_human_confirm for r in results),
        "agent_failures": sum(0 if r.agent_ok else 1 for r in results),
        "human_total_seconds": (
            round(sum(r.human_seconds for r in results if r.human_seconds), 2)
            if any(r.human_seconds for r in results)
            else None
        ),
    }