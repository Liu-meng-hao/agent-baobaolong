"""冒烟 05：HITL 中断与恢复。

对应 docs/01 第 9 节第 5 条。

这是「确认后处理」能力的地基：图能停在确认节点，恢复后继续执行。
不需要调用模型，纯图能力，所以不标 network。
"""

from __future__ import annotations

from typing import TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt


class Draft(TypedDict, total=False):
    todo_no: str
    approved: bool
    executed: bool


def propose(state: Draft) -> Draft:
    return {"todo_no": "OA-2026-0916-001"}


def confirm(state: Draft) -> Draft:
    """停在确认节点：把待确认内容交给 UI，等待人工答复。"""
    answer = interrupt(
        {
            "type": "todo_confirm",
            "todo_no": state.get("todo_no"),
            "ask": "确认创建该待办？",
        }
    )
    return {"approved": bool(answer)}


def execute(state: Draft) -> Draft:
    if not state.get("approved"):
        return {"executed": False}
    return {"executed": True}


def _build():
    graph = StateGraph(Draft)
    graph.add_node("propose", propose)
    graph.add_node("confirm", confirm)
    graph.add_node("execute", execute)
    graph.add_edge(START, "propose")
    graph.add_edge("propose", "confirm")
    graph.add_edge("confirm", "execute")
    graph.add_edge("execute", END)
    return graph.compile(checkpointer=MemorySaver())


def test_interrupt_then_resume_approves() -> None:
    app = _build()
    config = {"configurable": {"thread_id": "hitl-1"}}

    first = app.invoke({}, config)
    assert "__interrupt__" in first, "应当停在确认节点"
    payload = first["__interrupt__"][0].value
    assert payload["todo_no"] == "OA-2026-0916-001"

    second = app.invoke(Command(resume=True), config)
    assert second.get("approved") is True
    assert second.get("executed") is True


def test_interrupt_then_resume_rejects() -> None:
    app = _build()
    config = {"configurable": {"thread_id": "hitl-2"}}

    app.invoke({}, config)
    second = app.invoke(Command(resume=False), config)

    assert second.get("approved") is False
    assert second.get("executed") is False
