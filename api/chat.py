"""D1 前端 v4 的 JSON 路由:会话树 / 追问 / 办理记节点 / 调用链。

只新增,不改资产。装配依赖由 app.py 注入(current_session),避免循环导入。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from services import chat_session as cs
from services.session import Session


class SendBody(BaseModel):
    session_id: str
    parent_node_id: str | None = None
    text: str


class AppendBody(BaseModel):
    session_id: str
    parent_node_id: str | None = None
    kind: str = "sys"
    title: str = "办理记录"
    q: str | None = None
    a_markdown: str = ""
    badge: str | None = None
    refs: list[str] = []
    tools: list[str] = []
    trace: dict[str, Any] | None = None


def build_router(current_session) -> APIRouter:
    r = APIRouter()

    @r.get("/api/chat/sessions")
    def sessions(identity: str = "", new: int = 0, session: Session = Depends(current_session)):
        ident = identity or session.policy.role_id
        if new:
            s = cs.create_session(ident, "", session)
            return {"count": 1, "items": [s]}
        items = cs.list_sessions(ident, session)
        return {"count": len(items), "items": items}

    @r.get("/api/chat/tree")
    def tree(session_id: str, session: Session = Depends(current_session)):
        try:
            return cs.get_tree(session_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="会话不存在")

    @r.post("/api/chat/send")
    def send(body: SendBody, session: Session = Depends(current_session)):
        try:
            return cs.send(body.session_id, body.parent_node_id, body.text, session)
        except KeyError:
            raise HTTPException(status_code=404, detail="会话不存在")

    @r.post("/api/chat/append")
    def append(body: AppendBody, session: Session = Depends(current_session)):
        try:
            node = cs.append_node(
                body.session_id, body.parent_node_id, body.model_dump(), session
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="会话不存在")
        return {"node": node}

    @r.get("/api/traces/{trace_id}")
    def trace(trace_id: str, session: Session = Depends(current_session)):
        t = cs.get_trace(trace_id)
        if t is None:
            return JSONResponse({"error": "trace 不存在"}, status_code=404)
        return t

    return r